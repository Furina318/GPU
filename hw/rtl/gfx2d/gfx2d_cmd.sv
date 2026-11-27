// ============================================================================
//  gfx2d_cmd —— 2D 命令 FSM + 固定功能像素生成/光栅化
//
//  支持 GFX.md 的 2D_SET_REG / 2D_FILL / 2D_BLIT / 2D_DRAW / 2D_FLUSH。
//  BLIT 支持 ARGB8888/RGB565、翻转、颜色键、非紧凑 stride 和重叠拒绝；
//  DRAW 支持 vtx_format=0、prim=0、top-left 覆盖、scissor 和 BLEND 0/1/2。
//  0x15..0x17 保留，收完 payload 后报 BAD_PARAM。
//
//  坐标/裁剪/地址语义严格按 GFX.md:
//    * dst_addr 是 (x,y) 像素锚点，不是行首;
//    * x/y 只用于校验/裁剪，实际地址由 dst_addr + dy*stride + dx*bpp 推;
//    * scissor 只裁剪，不改变命令的 x+w/y+h 越界规则;
//    * BLIT 的翻转发生在目标坐标，源地址按目标 dx/dy 反推。
// ============================================================================

module gfx2d_cmd (
    input  wire        clk,
    input  wire        rst,

    // CP engine command interface
    input  wire        cmd_valid,
    output logic       cmd_ready,
    input  wire [7:0]  cmd_opcode,
    input  wire [15:0] cmd_len,
    input  wire        cmd_wvalid,
    input  wire [31:0] cmd_wdata,
    input  wire        cmd_wlast,

    output logic [2:0] status,
    output logic [3:0] error,
    input  wire        err_clr,

    // 2D registers
    output logic        regs_wr_en,
    output logic [15:0] regs_wr_off,
    output logic [31:0] regs_wr_val,
    input  wire         regs_wr_ok,
    input  wire [3:0]   regs_wr_err,
    input  wire [15:0]  fb_width,
    input  wire [15:0]  fb_height,
    input  wire [15:0]  fb_stride,
    input  wire [7:0]   fb_format,
    input  wire [31:0]  fb_base,
    input  wire [15:0]  scissor_x,
    input  wire [15:0]  scissor_y,
    input  wire [15:0]  scissor_w,
    input  wire [15:0]  scissor_h,
    input  wire [1:0]   blend_mode,

    // ROP
    output logic        rop_wr_valid,
    output logic [31:0] rop_wr_addr,
    output logic [31:0] rop_wr_data,
    output logic [3:0]  rop_wr_strb,
    input  wire         rop_wr_ready,
    output logic        line_wr_valid,
    input  wire         line_wr_ready,
    output logic [26:0] line_wr_line,
    output logic [7:0][31:0] line_wr_data,
    output logic [7:0][3:0]  line_wr_strb,
    output logic        rop_flush,
    input  wire         rop_flush_done,
    input  wire         rop_err,

    // ROP 目标读转发(混合用)
    output logic [31:2] rop_rd_addr,
    input  wire         rop_rd_hit,
    input  wire [31:0]  rop_rd_data,
    input  wire [3:0]   rop_rd_be,

    // AXI 读取数(BLIT 源像素)
    output logic        fetch_req,
    output logic        fetch_invalidate,
    output logic [31:0] fetch_addr,
    input  wire         fetch_ready,
    input  wire         fetch_rsp_valid,
    input  wire [31:0]  fetch_rsp_data,
    input  wire         fetch_hit,
    input  wire [31:0]  fetch_hit_data,
    input  wire [7:0][31:0] fetch_line_data,
    input  wire         fetch_err
);

    localparam logic [7:0] OP_FILL    = 8'h10;
    localparam logic [7:0] OP_BLIT    = 8'h11;
    localparam logic [7:0] OP_DRAW    = 8'h12;
    localparam logic [7:0] OP_SET_REG = 8'h13;
    localparam logic [7:0] OP_FLUSH   = 8'h14;

    localparam logic [3:0] ERR_NONE          = 4'd0;
    localparam logic [3:0] ERR_BAD_FORMAT    = 4'd1;
    localparam logic [3:0] ERR_BAD_REG       = 4'd2;
    localparam logic [3:0] ERR_BAD_ALIGN     = 4'd3;
    localparam logic [3:0] ERR_OUT_OF_RANGE  = 4'd4;
    localparam logic [3:0] ERR_BAD_PRIM      = 4'd5;
    localparam logic [3:0] ERR_BAD_PARAM     = 4'd6;
    localparam logic [3:0] ERR_BUS_ERROR     = 4'd7;
    localparam logic [31:0] MMIO_END         = 32'h0000_1000;

    typedef enum logic [5:0] {
        S_IDLE,
        S_COLLECT,
        S_EXEC_SET,
        S_EXEC_FILL,
        S_FILL_PIX,
        S_FILL_LINE,
        S_FILL_TGT,
        S_FILL_BLEND,
        S_FILL_FLUSH,
        S_EXEC_BLIT,
        S_BLIT_FETCH,
        S_BLIT_WAIT,
        S_BLIT_TGT,
        S_BLIT_WRITE,
        S_BLIT_BLEND,
        S_BLIT_ADV,
        S_BLIT_LINE_FETCH,
        S_BLIT_LINE_WRITE,
        S_BLIT_ROW_FLUSH,
        S_BLIT_FLUSH,
        S_EXEC_DRAW,
        S_DRAW_VTX,
        S_DRAW_VTX_WAIT,
        S_DRAW_SETUP,
        S_DRAW_PIX,
        S_DRAW_TGT,
        S_DRAW_WRITE,
        S_DRAW_BLEND,
        S_DRAW_ADV,
        S_DRAW_NEXT,
        S_DRAW_FLUSH,
        S_FLUSH,
        S_DONE,
        S_ERROR
    } state_e;

    state_e state;

    logic [7:0]  op_q;
    logic [15:0] len_q;
    logic [3:0]  expected;
    logic [3:0]  param_cnt;
    logic [31:0] param_mem [0:7];
    logic        unsupported;

    logic [31:0] error_q;
    logic [31:0] fill_color;
    logic [7:0]  fill_format;
    logic [31:0] fill_x0, fill_x1, fill_y1;
    logic [31:0] cur_x, cur_y;
    logic [31:0] row_addr, cur_addr;
    logic [31:0] fill_line_addr;
    logic [4:0]  fill_line_off;
    logic [31:0] fill_bytes_left;
    logic [31:0] fill_row_bytes;
    wire  [31:0] fill_off32 = {27'h0, fill_line_off};
    wire  [31:0] fill_next_row = row_addr + stride_eff32;
    logic [31:0] fill_line_left;
    logic [31:0] fill_lpx;

    logic [31:0] bpp_bytes;
    logic [31:0] stride_eff32;
    logic [63:0] fb_bytes64;

    assign bpp_bytes   = (fb_format == 8'd1) ? 32'd2 : 32'd4;
    assign fill_lpx    = (fb_format == 8'd1) ? 32'd16 : 32'd8;
    assign stride_eff32 = (fb_stride != 16'h0)
                        ? {16'h0, fb_stride}
                        : ({16'h0, fb_width} * bpp_bytes);
    assign fb_bytes64   = {32'h0, stride_eff32} * {48'h0, fb_height};

    always_comb begin
        cmd_ready = (state == S_IDLE) || (state == S_COLLECT) || (state == S_DONE);
    end

    always_comb begin
        regs_wr_en  = (state == S_EXEC_SET) && (param_mem[0][31:16] == 16'h0);
        regs_wr_off = param_mem[0][15:0];
        regs_wr_val = param_mem[1];
    end

    // ------------------------------------------------------------------
    // FILL 的几何/格式校验与裁剪框计算(组合)
    // ------------------------------------------------------------------
    logic [31:0] f_x, f_y, f_w, f_h;
    logic [31:0] f_x1, f_y1;
    logic [31:0] sx, sy, sw, sh;
    logic        scissor_en;
    logic        in_scissor;
    logic [3:0]  fill_err;
    logic        fill_has_pixels;
    logic [31:0] clip_x0, clip_x1, clip_y0, clip_y1;
    logic [31:0] row_init;

    // BLIT 参数/循环状态
    logic [31:0] b_src, b_dst, b_x, b_y, b_w, b_h, b_colkey;
    logic [15:0] b_sstride_raw;
    logic [3:0]  b_flags;
    logic [31:0] b_sbpp, b_dbpp, b_sstride_eff;
    logic [31:0] b_src_start, b_x1, b_y1;
    logic [31:0] b_src_hi, b_dst_hi;
    logic [3:0]  b_err;
    logic        b_has_pixels, b_in_scissor, b_scissor_ok;
    logic        b_fx, b_fy, b_ckey_en;
    logic [7:0]  b_sfmt;

    logic [31:0] blit_x, blit_y, blit_w, blit_h;
    logic        blit_row_flush_en;
    logic [31:0] blit_colkey, blit_dbpp;
    logic [31:0] blit_src_step, blit_src_row_step;
    logic        blit_ckey_en;
    logic [7:0]  blit_sfmt;
    logic [31:0] blit_cx, blit_cy;
    logic [31:0] blit_row_dst, blit_row_src, blit_cur_dst, blit_cur_src;
    logic [31:0] blit_sbits;
    logic [31:0] blit_out_data;
    logic [3:0]  blit_out_strb;
    logic [31:0] blit_line_src, blit_line_dst;
    logic [31:0] blit_line_left, blit_line_per_row, blit_line_y;
    logic [31:0] blit_line_dst_step, blit_line_src_step;
    logic [1:0]  blit_line_conv;
    logic [7:0][31:0] blit_line_data;
    logic [7:0][3:0]  blit_line_strb;
    logic             blit_pf_pending;
    logic             blit_pf_valid;
    logic [31:0]      blit_pf_req_addr;
    logic [31:0]      blit_pf_addr;
    logic [7:0][31:0] blit_pf_data;
    logic [31:0]      blit_next_src;
    logic             blit_has_next;

    logic [7:0]  cvt_r8, cvt_g8, cvt_b8;
    logic [4:0]  cvt_r5, cvt_b5;
    logic [5:0]  cvt_g6;

    // DRAW 顶点/光栅/像素状态
    logic [31:0] d_vtx_addr, d_tri_left;
    logic [15:0] d_word_idx;
    logic [2:0]  d_line_off;
    logic [3:0]  d_copy_cnt;
    logic [31:0] vbuf [0:17];
    logic [31:0] d_px, d_py;
    logic [31:0] d_bx0, d_bx1, d_by0, d_by1;
    logic [31:0] d_cur_addr;
    logic [31:0] d_pix_rgba;
    logic [3:0]  d_pix_strb;
    logic [7:0]  d_r0, d_g0, d_b0, d_a0;
    logic [7:0]  d_r1, d_g1, d_b1, d_a1;
    logic [7:0]  d_r2, d_g2, d_b2, d_a2;
    logic signed [31:0] d_x0, d_y0, d_x1, d_y1, d_x2, d_y2;
    logic signed [63:0] d_area, d_e0, d_e1, d_e2, d_num;
    logic [63:0] d_inv_area;
    logic signed [63:0] d_row_e0, d_row_e1, d_row_e2;
    logic signed [63:0] d_dx0, d_dy0, d_dx1, d_dy1, d_dx2, d_dy2;
    logic signed [63:0] d_sgn;
    logic        d_tl0, d_tl1, d_tl2;
    logic        d_clip_en;
    logic [3:0]  d_err;

    function automatic logic signed [31:0] f32_to_q16(input logic [31:0] bits);
        logic        sign;
        logic [7:0]  exp;
        logic [23:0] mant;
        logic [31:0] sig;
        int          shf;
        begin
            sign = bits[31];
            exp  = bits[30:23];
            mant = {1'b1, bits[22:0]};
            if (exp == 8'h0) begin
                f32_to_q16 = 32'sd0;
            end else if (exp < 8'd112) begin
                f32_to_q16 = 32'sd0;
            end else if (exp >= 8'd150) begin
                f32_to_q16 = sign ? 32'sh8000_0000 : 32'sh7fff_ffff;
            end else begin
                shf = int'(exp) - 134;
                if (shf > 7) begin
                    f32_to_q16 = sign ? 32'sh8000_0000 : 32'sh7fff_ffff;
                end else if (shf >= 0) begin
                    sig = {8'h0, mant} << shf;
                    f32_to_q16 = sign ? -$signed(sig) : $signed(sig);
                end else begin
                    sig = ({8'h0, mant} + (32'd1 << (-shf - 1))) >> (-shf);
                    f32_to_q16 = sign ? -$signed(sig) : $signed(sig);
                end
            end
        end
    endfunction

    function automatic logic [7:0] q16_to_u8(input logic signed [31:0] q);
        int v;
        begin
            v = (int'(q) * 255 + 32768) >>> 16;
            if (v < 0)        q16_to_u8 = 8'd0;
            else if (v > 255) q16_to_u8 = 8'd255;
            else              q16_to_u8 = v[7:0];
        end
    endfunction

    function automatic logic signed [63:0] edge64(
        input logic signed [31:0] ax, ay, bx, by, px, py);
        begin
            edge64 = (64'(bx) - 64'(ax)) * (64'(py) - 64'(ay))
                   - (64'(by) - 64'(ay)) * (64'(px) - 64'(ax));
        end
    endfunction

    function automatic logic [31:0] max_u32(input logic [31:0] a, input logic [31:0] b);
        max_u32 = (a > b) ? a : b;
    endfunction
    function automatic logic [31:0] min_u32(input logic [31:0] a, input logic [31:0] b);
        min_u32 = (a < b) ? a : b;
    endfunction

    function automatic logic [4:0] u8_to_u5(input logic [7:0] v);
        u8_to_u5 = 5'((int'(v) * 31 + 127) / 255);
    endfunction
    function automatic logic [5:0] u8_to_u6(input logic [7:0] v);
        u8_to_u6 = 6'((int'(v) * 63 + 127) / 255);
    endfunction
    function automatic logic [7:0] u5_to_u8(input logic [4:0] v);
        u5_to_u8 = 8'((int'(v) * 255 + 15) / 31);
    endfunction
    function automatic logic [7:0] u6_to_u8(input logic [5:0] v);
        u6_to_u8 = 8'((int'(v) * 255 + 31) / 63);
    endfunction

    // ------------------------------------------------------------------
    // 目标读 + 混合
    // ------------------------------------------------------------------
    logic [1:0]  blend_q;
    logic [31:0] tgt_addr, tgt_word;
    logic [3:0]  tgt_mask;
    logic        tgt_rd_full;
    logic [31:0] tgt_merge_mask;
    logic [7:0]  blend_sr, blend_sg, blend_sb, blend_sa;
    logic [31:0] blend_8888;
    logic [15:0] blend_565;
    logic [31:0] blend_word;
    logic [3:0]  blend_strb;

    assign rop_rd_addr = tgt_addr[31:2];
    assign tgt_mask    = (fb_format == 8'd1)
                       ? (tgt_addr[1] ? 4'b1100 : 4'b0011)
                       : 4'hf;
    assign tgt_rd_full = rop_rd_hit && ((rop_rd_be & tgt_mask) == tgt_mask);
    assign tgt_merge_mask = {{8{rop_rd_be[3]}}, {8{rop_rd_be[2]}},
                             {8{rop_rd_be[1]}}, {8{rop_rd_be[0]}}};

    always_comb begin
        if (fill_format == 8'd1) begin
            blend_sr = u5_to_u8(fill_color[15:11]);
            blend_sg = u6_to_u8(fill_color[10:5]);
            blend_sb = u5_to_u8(fill_color[4:0]);
            blend_sa = 8'd255;
        end else begin
            blend_sr = fill_color[23:16];
            blend_sg = fill_color[15:8];
            blend_sb = fill_color[7:0];
            blend_sa = fill_color[31:24];
        end
        if (state == S_BLIT_WAIT || state == S_BLIT_TGT ||
            state == S_BLIT_WRITE || state == S_BLIT_BLEND) begin
            if (blit_sfmt == 8'd1) begin
                blend_sr = u5_to_u8(blit_sbits[15:11]);
                blend_sg = u6_to_u8(blit_sbits[10:5]);
                blend_sb = u5_to_u8(blit_sbits[4:0]);
                blend_sa = 8'd255;
            end else begin
                blend_sr = blit_sbits[23:16];
                blend_sg = blit_sbits[15:8];
                blend_sb = blit_sbits[7:0];
                blend_sa = blit_sbits[31:24];
            end
        end
        if (state == S_DRAW_TGT || state == S_DRAW_WRITE ||
            state == S_DRAW_BLEND) begin
            blend_sr = d_pix_rgba[23:16];
            blend_sg = d_pix_rgba[15:8];
            blend_sb = d_pix_rgba[7:0];
            blend_sa = d_pix_rgba[31:24];
        end
    end

    gfx2d_blend u_blend (
        .mode     (blend_q),
        .src_r    (blend_sr),
        .src_g    (blend_sg),
        .src_b    (blend_sb),
        .src_a    (blend_sa),
        .dst_word (tgt_word),
        .dst_upper(tgt_addr[1]),
        .pix_8888 (blend_8888),
        .pix_565  (blend_565)
    );

    always_comb begin
        if (fb_format == 8'd1) begin
            blend_word = tgt_addr[1] ? {blend_565, 16'h0}
                                     : {16'h0, blend_565};
            blend_strb = tgt_addr[1] ? 4'b1100 : 4'b0011;
        end else begin
            blend_word = blend_8888;
            blend_strb = 4'hf;
        end
    end

    always_comb begin
        f_x  = {16'h0, param_mem[2][15:0]};
        f_y  = {16'h0, param_mem[2][31:16]};
        f_w  = {16'h0, param_mem[3][15:0]};
        f_h  = {16'h0, param_mem[3][31:16]};
        f_x1 = f_x + f_w;
        f_y1 = f_y + f_h;

        sx = {16'h0, scissor_x};
        sy = {16'h0, scissor_y};
        sw = {16'h0, scissor_w};
        sh = {16'h0, scissor_h};

        scissor_en = (scissor_w != 16'h0) && (scissor_h != 16'h0);
        in_scissor = scissor_en &&
                     (f_x >= sx) && (f_y >= sy) &&
                     (f_x1 <= (sx + sw)) && (f_y1 <= (sy + sh));

        fill_err        = ERR_NONE;
        fill_has_pixels = 1'b0;
        clip_x0 = 32'h0;
        clip_x1 = 32'h0;
        clip_y0 = 32'h0;
        clip_y1 = 32'h0;
        row_init = 32'h0;

        if (fb_width == 16'h0 || fb_height == 16'h0 || fb_format > 8'd1) begin
            fill_err = ERR_BAD_FORMAT;
        end else if (f_w == 32'h0 || f_h == 32'h0) begin
            fill_err = ERR_BAD_PARAM;
        end else if ((bpp_bytes == 32'd4) ? (param_mem[0][1:0] != 2'b00)
                                          : (param_mem[0][0] != 1'b0)) begin
            fill_err = ERR_BAD_ALIGN;
        end else if ((fb_stride != 16'h0) &&
                     ((fb_stride[1:0] != 2'b00) ||
                      ({16'h0, fb_stride} < ({16'h0, fb_width} * bpp_bytes)))) begin
            fill_err = ERR_BAD_REG;
        end else if (({32'h0, param_mem[0]} < {32'h0, fb_base}) ||
                     (({32'h0, param_mem[0]} - {32'h0, fb_base}) +
                      {32'h0, bpp_bytes} > fb_bytes64)) begin
            fill_err = ERR_OUT_OF_RANGE;
        end else if ((f_x1 > {16'h0, fb_width}) ||
                     (f_y1 > {16'h0, fb_height})) begin
            if (!in_scissor) fill_err = ERR_OUT_OF_RANGE;
        end

        if (fill_err == ERR_NONE) begin
            if (scissor_en) begin
                clip_x0 = max_u32(f_x, sx);
                clip_x1 = min_u32(f_x1, sx + sw);
                clip_y0 = max_u32(f_y, sy);
                clip_y1 = min_u32(f_y1, sy + sh);
            end else begin
                clip_x0 = f_x;
                clip_x1 = f_x1;
                clip_y0 = f_y;
                clip_y1 = f_y1;
            end

            fill_has_pixels = (clip_x1 > clip_x0) && (clip_y1 > clip_y0);
            row_init = param_mem[0]
                     + ((clip_y0 - f_y) * stride_eff32)
                     + ((clip_x0 - f_x) * bpp_bytes);
        end
    end

    // ------------------------------------------------------------------
    // DRAW 校验/顶点/光栅化(组合)
    // ------------------------------------------------------------------
    logic signed [31:0] d_minx, d_maxx, d_miny, d_maxy;
    logic signed [31:0] d_sx, d_sy, d_sw, d_sh;
    logic        d_bbox_valid;

    always_comb begin
        d_err       = ERR_NONE;
        d_clip_en   = param_mem[3][0];

        if (param_mem[2][31:16] != 16'h0 || param_mem[4] != 32'h0 ||
            param_mem[5] != 32'h0) begin
            d_err = ERR_BAD_PARAM;
        end else if (param_mem[3][31:1] != 31'h0) begin
            d_err = ERR_BAD_PARAM;
        end else if (fb_width == 16'h0 || fb_height == 16'h0 || fb_format > 8'd1) begin
            d_err = ERR_BAD_FORMAT;
        end else if (param_mem[2][15:8] != 8'h0) begin
            d_err = ERR_BAD_PRIM;
        end else if (param_mem[2][7:0] != 8'h0) begin
            d_err = ERR_BAD_FORMAT;
        end else if ((param_mem[1] < 32'd3) || ((param_mem[1] % 32'd3) != 32'd0)) begin
            d_err = ERR_BAD_PRIM;
        end else if (param_mem[0][1:0] != 2'b00) begin
            d_err = ERR_BAD_ALIGN;
        end else if (param_mem[0] < MMIO_END) begin
            d_err = ERR_OUT_OF_RANGE;
        end
    end

    // 每三角形 3×6×f32 = 72B = 18 个 32b 字；vbuf 保持原始位型。
    always_comb begin
        d_x0 = f32_to_q16(vbuf[0]);
        d_y0 = f32_to_q16(vbuf[1]);
        d_r0 = q16_to_u8(f32_to_q16(vbuf[2]));
        d_g0 = q16_to_u8(f32_to_q16(vbuf[3]));
        d_b0 = q16_to_u8(f32_to_q16(vbuf[4]));
        d_a0 = q16_to_u8(f32_to_q16(vbuf[5]));
        d_x1 = f32_to_q16(vbuf[6]);
        d_y1 = f32_to_q16(vbuf[7]);
        d_r1 = q16_to_u8(f32_to_q16(vbuf[8]));
        d_g1 = q16_to_u8(f32_to_q16(vbuf[9]));
        d_b1 = q16_to_u8(f32_to_q16(vbuf[10]));
        d_a1 = q16_to_u8(f32_to_q16(vbuf[11]));
        d_x2 = f32_to_q16(vbuf[12]);
        d_y2 = f32_to_q16(vbuf[13]);
        d_r2 = q16_to_u8(f32_to_q16(vbuf[14]));
        d_g2 = q16_to_u8(f32_to_q16(vbuf[15]));
        d_b2 = q16_to_u8(f32_to_q16(vbuf[16]));
        d_a2 = q16_to_u8(f32_to_q16(vbuf[17]));

        d_area = edge64(d_x0, d_y0, d_x1, d_y1, d_x2, d_y2);
        d_sgn  = (d_area < 0) ? -64'sd1 : 64'sd1;
        d_area = (d_area < 0) ? -d_area : d_area;
        d_inv_area = (64'd1 << 48) / d_area;
        d_tl0  = ((d_sgn * (64'(d_y1) - 64'(d_y0))) > 0) ||
                 (((d_sgn * (64'(d_y1) - 64'(d_y0))) == 0) &&
                  ((d_sgn * (64'(d_x1) - 64'(d_x0))) < 0));
        d_tl1  = ((d_sgn * (64'(d_y2) - 64'(d_y1))) > 0) ||
                 (((d_sgn * (64'(d_y2) - 64'(d_y1))) == 0) &&
                  ((d_sgn * (64'(d_x2) - 64'(d_x1))) < 0));
        d_tl2  = ((d_sgn * (64'(d_y0) - 64'(d_y2))) > 0) ||
                 (((d_sgn * (64'(d_y0) - 64'(d_y2))) == 0) &&
                  ((d_sgn * (64'(d_x0) - 64'(d_x2))) < 0));

        d_minx = (d_x0 < d_x1) ? ((d_x0 < d_x2) ? d_x0 : d_x2)
                               : ((d_x1 < d_x2) ? d_x1 : d_x2);
        d_maxx = (d_x0 > d_x1) ? ((d_x0 > d_x2) ? d_x0 : d_x2)
                               : ((d_x1 > d_x2) ? d_x1 : d_x2);
        d_miny = (d_y0 < d_y1) ? ((d_y0 < d_y2) ? d_y0 : d_y2)
                               : ((d_y1 < d_y2) ? d_y1 : d_y2);
        d_maxy = (d_y0 > d_y1) ? ((d_y0 > d_y2) ? d_y0 : d_y2)
                               : ((d_y1 > d_y2) ? d_y1 : d_y2);

        d_bx0 = (d_minx <= 0) ? 32'h0 : (d_minx >>> 16);
        d_by0 = (d_miny <= 0) ? 32'h0 : (d_miny >>> 16);
        d_bx1 = ((d_maxx + 32'sd65535) >>> 16);
        d_by1 = ((d_maxy + 32'sd65535) >>> 16);
        if (d_bx1 >= {16'h0, fb_width})  d_bx1 = {16'h0, fb_width} - 32'd1;
        if (d_by1 >= {16'h0, fb_height}) d_by1 = {16'h0, fb_height} - 32'd1;
        d_bbox_valid = (d_bx0 <= d_bx1) && (d_by0 <= d_by1) && (d_maxx >= 0) &&
                       (d_maxy >= 0) && (d_area != 0);

        d_dx0 = (64'($signed(d_x1)) - 64'($signed(d_x0))) <<< 16;
        d_dy0 = (64'($signed(d_y1)) - 64'($signed(d_y0))) <<< 16;
        d_dx1 = (64'($signed(d_x2)) - 64'($signed(d_x1))) <<< 16;
        d_dy1 = (64'($signed(d_y2)) - 64'($signed(d_y1))) <<< 16;
        d_dx2 = (64'($signed(d_x0)) - 64'($signed(d_x2))) <<< 16;
        d_dy2 = (64'($signed(d_y0)) - 64'($signed(d_y2))) <<< 16;

        d_sx = {16'h0, scissor_x};
        d_sy = {16'h0, scissor_y};
        d_sw = {16'h0, scissor_w};
        d_sh = {16'h0, scissor_h};
    end

    // 当前像素的覆盖/插值；d_px/d_py 由 FSM 维护。
    always_comb begin
        d_cur_addr = fb_base
                   + (d_py * stride_eff32)
                   + (d_px * bpp_bytes);

        d_num = d_e1 * 64'(d_r0) + d_e2 * 64'(d_r1) + d_e0 * 64'(d_r2);
        d_pix_rgba[23:16] = 8'((d_num * d_inv_area + 64'sd140737488355328) >> 48);
        d_num = d_e1 * 64'(d_g0) + d_e2 * 64'(d_g1) + d_e0 * 64'(d_g2);
        d_pix_rgba[15:8]  = 8'((d_num * d_inv_area + 64'sd140737488355328) >> 48);
        d_num = d_e1 * 64'(d_b0) + d_e2 * 64'(d_b1) + d_e0 * 64'(d_b2);
        d_pix_rgba[7:0]   = 8'((d_num * d_inv_area + 64'sd140737488355328) >> 48);
        d_num = d_e1 * 64'(d_a0) + d_e2 * 64'(d_a1) + d_e0 * 64'(d_a2);
        d_pix_rgba[31:24] = 8'((d_num * d_inv_area + 64'sd140737488355328) >> 48);

        d_pix_strb = (fb_format == 8'd1)
                   ? (d_cur_addr[1] ? 4'b1100 : 4'b0011) : 4'hf;
    end

    // ------------------------------------------------------------------
    // BLIT 的几何/格式校验与起始地址(组合)
    // ------------------------------------------------------------------
    always_comb begin
        b_src         = param_mem[0];
        b_dst         = param_mem[1];
        b_sstride_raw = param_mem[2][15:0];
        b_x           = {16'h0, param_mem[3][15:0]};
        b_y           = {16'h0, param_mem[3][31:16]};
        b_w           = {16'h0, param_mem[4][15:0]};
        b_h           = {16'h0, param_mem[4][31:16]};
        b_flags       = param_mem[5][3:0];
        b_colkey      = param_mem[6];
        b_fx          = b_flags[1];
        b_fy          = b_flags[2];
        b_ckey_en     = b_flags[0];
        b_sfmt        = {7'h0, b_flags[3]};
        b_sbpp        = b_flags[3] ? 32'd2 : 32'd4;
        b_dbpp        = bpp_bytes;
        b_sstride_eff = (b_sstride_raw != 16'h0)
                      ? {16'h0, b_sstride_raw}
                      : (b_w * b_sbpp);

        b_err        = ERR_NONE;
        b_has_pixels = 1'b0;
        b_src_start  = 32'h0;
        b_x1         = b_x + b_w;
        b_y1         = b_y + b_h;
        b_scissor_ok = 1'b0;
        b_src_hi     = b_src + ((b_h - 32'd1) * b_sstride_eff) + (b_w * b_sbpp);
        b_dst_hi     = b_dst + ((b_h - 32'd1) * stride_eff32) + (b_w * b_dbpp);

        if (param_mem[2][31:16] != 16'h0) begin
            b_err = ERR_BAD_PARAM;                      // src_stride 保留位
        end else if (param_mem[5][31:4] != 28'h0) begin
            b_err = ERR_BAD_PARAM;                      // flags 保留位
        end else if (fb_width == 16'h0 || fb_height == 16'h0 || fb_format > 8'd1) begin
            b_err = ERR_BAD_FORMAT;
        end else if (b_w == 32'h0 || b_h == 32'h0) begin
            b_err = ERR_BAD_PARAM;
        end else if ((b_sbpp == 32'd4) ? (b_src[1:0] != 2'b00)
                                        : (b_src[0] != 1'b0)) begin
            b_err = ERR_BAD_ALIGN;
        end else if ((b_dbpp == 32'd4) ? (b_dst[1:0] != 2'b00)
                                        : (b_dst[0] != 1'b0)) begin
            b_err = ERR_BAD_ALIGN;
        end else if (b_sstride_raw[1:0] != 2'b00) begin
            b_err = ERR_BAD_ALIGN;
        end else if ((b_sstride_raw != 16'h0) &&
                     ({16'h0, b_sstride_raw} < (b_w * b_sbpp))) begin
            b_err = ERR_BAD_PARAM;
        end else if ((b_dst < fb_base) ||
                     (({32'h0, b_dst} - {32'h0, fb_base}) +
                      {32'h0, b_dbpp} > fb_bytes64)) begin
            b_err = ERR_OUT_OF_RANGE;
        end else if ((b_src < b_dst_hi) && (b_dst < b_src_hi)) begin
            b_err = ERR_BAD_PARAM;                      // 源/目标重叠不支持
        end else if (b_src < MMIO_END) begin
            b_err = ERR_OUT_OF_RANGE;
        end else if ((b_x1 > {16'h0, fb_width}) ||
                     (b_y1 > {16'h0, fb_height})) begin
            b_err = ERR_OUT_OF_RANGE;
        end else begin
            b_scissor_ok = !scissor_en ||
                           ((b_x < (sx + sw)) && (b_x1 > sx) &&
                            (b_y < (sy + sh)) && (b_y1 > sy));
            b_has_pixels = b_scissor_ok;
            b_src_start  = b_src
                         + (b_fy ? ((b_h - 32'd1) * b_sstride_eff) : 32'h0)
                         + (b_fx ? ((b_w - 32'd1) * b_sbpp) : 32'h0);
        end
    end

    // 当前 BLIT 像素是否落在 scissor 内(组合, 用于省掉被裁像素的读)
    always_comb begin
        b_in_scissor = !scissor_en ||
                       (((blit_x + blit_cx) >= sx) &&
                        ((blit_x + blit_cx) < (sx + sw)) &&
                        ((blit_y + blit_cy) >= sy) &&
                        ((blit_y + blit_cy) < (sy + sh)));
    end

    // 源格式 -> 目标格式; 同格式直接透传, 保证与参考模型的 round-trip 一致。
    always_comb begin
        cvt_r5 = u8_to_u5(blit_sbits[23:16]);
        cvt_g6 = u8_to_u6(blit_sbits[15:8]);
        cvt_b5 = u8_to_u5(blit_sbits[7:0]);
        cvt_r8 = u5_to_u8(blit_sbits[15:11]);
        cvt_g8 = u6_to_u8(blit_sbits[10:5]);
        cvt_b8 = u5_to_u8(blit_sbits[4:0]);

        if (blit_sfmt == fb_format) begin
            blit_out_data = blit_sbits;
        end else if (blit_sfmt == 8'd0) begin
            blit_out_data = {16'h0, cvt_r5, cvt_g6, cvt_b5};
        end else begin
            blit_out_data = {8'hFF, cvt_r8, cvt_g8, cvt_b8};
        end
    end

    logic [31:0] fetch_sbits;
    logic [31:0] fetch_word;
    logic        fetch_ckey_hit;
    always_comb begin
        fetch_word = fetch_hit ? fetch_hit_data : fetch_rsp_data;
        fetch_sbits = (blit_sfmt == 8'd0)
                    ? fetch_word
                    : (blit_cur_src[1] ? {16'h0, fetch_word[31:16]}
                                       : {16'h0, fetch_word[15:0]});
        fetch_ckey_hit = blit_ckey_en &&
                         ((blit_sfmt == 8'd0)
                          ? (fetch_sbits == blit_colkey)
                          : (fetch_sbits[15:0] == blit_colkey[15:0]));
    end

    logic [31:0] d_fetch_addr;
    assign d_fetch_addr = (d_vtx_addr + ({16'h0, d_word_idx} * 32'd4)) & 32'hffff_ffe0;
    assign d_line_off = (d_vtx_addr[4:2] + d_word_idx[2:0]) & 3'b111;
    assign d_copy_cnt = 4'd8 - {1'b0, d_line_off};

    // BLIT 行路径: 预取下一段/下一行源行.
    always_comb begin
        blit_has_next = 1'b0;
        blit_next_src = 32'h0;
        if (state == S_BLIT_LINE_WRITE) begin
            if (blit_line_left > 32'd1) begin
                blit_has_next = 1'b1;
                blit_next_src = blit_line_src + (b_fx ? -blit_line_src_step : blit_line_src_step);
            end else if (blit_line_y < (b_h - 32'd1)) begin
                blit_has_next = 1'b1;
                blit_next_src = blit_line_src
                              + (b_fy ? -b_sstride_eff : b_sstride_eff)
                              + (b_fx ? (blit_line_per_row - 32'd1) * blit_line_src_step
                                      : (32'd0 - (blit_line_per_row - 32'd1) * blit_line_src_step));
            end
        end
    end

    always_comb begin
        fetch_invalidate = (state == S_EXEC_FILL) || (state == S_EXEC_BLIT) ||
                           (state == S_EXEC_DRAW);
        fetch_req  = ((state == S_BLIT_FETCH) && b_in_scissor) ||
                     ((state == S_BLIT_LINE_FETCH) &&
                      !blit_pf_pending && !blit_pf_valid) ||
                     (state == S_BLIT_LINE_WRITE && blit_has_next &&
                      !blit_pf_pending && !blit_pf_valid) ||
                     ((state == S_FILL_TGT || state == S_BLIT_TGT ||
                       state == S_DRAW_TGT) && !tgt_rd_full) ||
                     (state == S_DRAW_VTX);
        fetch_addr = (state == S_FILL_TGT || state == S_BLIT_TGT ||
                      state == S_DRAW_TGT)
                   ? tgt_addr
                   : ((state == S_DRAW_VTX) ? d_fetch_addr
                   : ((state == S_BLIT_LINE_FETCH) ? blit_line_src
                   : ((state == S_BLIT_LINE_WRITE) ? blit_next_src : blit_cur_src)));
    end

    always_comb begin
        rop_wr_valid = ((state == S_FILL_PIX) && (blend_q == 2'h0)) ||
                       (state == S_FILL_BLEND) ||
                       ((state == S_BLIT_WRITE) && (blend_q == 2'h0)) ||
                       (state == S_BLIT_BLEND) ||
                       ((state == S_DRAW_WRITE) && (blend_q == 2'h0)) ||
                       (state == S_DRAW_BLEND);
        rop_wr_addr  = cur_addr;
        rop_wr_data  = fill_color;
        rop_wr_strb  = 4'hf;

        if (state == S_BLIT_WRITE || state == S_BLIT_BLEND) begin
            rop_wr_addr = blit_cur_dst;
            rop_wr_data = (blend_q != 2'h0)
                        ? blend_word
                        : ((fb_format == 8'd1)
                           ? (blit_cur_dst[1] ? {blit_out_data[15:0], 16'h0}
                                              : {16'h0, blit_out_data[15:0]})
                           : blit_out_data);
            rop_wr_strb = (blend_q != 2'h0) ? blend_strb : blit_out_strb;
        end else if (state == S_DRAW_WRITE || state == S_DRAW_BLEND) begin
            rop_wr_addr = d_cur_addr;
            rop_wr_data = (blend_q != 2'h0) ? blend_word
                        : ((fb_format == 8'd1)
                           ? (d_cur_addr[1] ? {d_pix_rgba[15:0], 16'h0}
                                            : {16'h0, d_pix_rgba[15:0]})
                           : d_pix_rgba);
            rop_wr_strb = (blend_q != 2'h0) ? blend_strb : d_pix_strb;
        end else if (state == S_FILL_BLEND) begin
            rop_wr_data = blend_word;
            rop_wr_strb = blend_strb;
        end else if (fill_format == 8'd1) begin
            if (cur_addr[1]) begin
                rop_wr_data = {fill_color[15:0], 16'h0};
                rop_wr_strb = 4'b1100;
            end else begin
                rop_wr_data = {16'h0, fill_color[15:0]};
                rop_wr_strb = 4'b0011;
            end
        end
    end

    always_comb begin
        blit_out_strb = 4'hf;
        if (fb_format == 8'd1) begin
            blit_out_strb = blit_cur_dst[1] ? 4'b1100 : 4'b0011;
        end
    end

    // ARGB8888 -> RGB565, 8 像素一行.
    function automatic [15:0] argb_to_565(input [23:0] p);
        logic [7:0] r, g, b;
        logic [4:0] r5, b5;
        logic [5:0] g6;
        r = p[23:16];
        g = p[15:8];
        b = p[7:0];
        r5 = 5'((r * 31 + 127) / 255);
        g6 = 6'((g * 63 + 127) / 255);
        b5 = 5'((b * 31 + 127) / 255);
        argb_to_565 = {r5, g6, b5};
    endfunction

    // RGB565 -> ARGB8888.
    function automatic [31:0] rgb565_to_argb(input [15:0] p);
        logic [7:0] r8, g8, b8;
        r8 = 8'((p[15:11] * 255 + 15) / 31);
        g8 = 8'((p[10:5] * 255 + 31) / 63);
        b8 = 8'((p[4:0] * 255 + 15) / 31);
        rgb565_to_argb = {8'hFF, r8, g8, b8};
    endfunction

    // BLIT 行快路径的 HFlip + 颜色键 strobe.
    task automatic blit_line_load(input logic [7:0][31:0] raw);
        logic [7:0][31:0] rev;
        for (int w = 0; w < 8; w++) begin
            if (!b_fx) rev[w] = raw[w];
            else if (fb_format == 8'd1)
                rev[w] = {raw[7-w][15:0], raw[7-w][31:16]};
            else
                rev[w] = raw[7-w];
        end
        for (int w = 0; w < 8; w++) begin
            if (blit_line_conv == 2'd1) begin
                // ARGB -> RGB565: 8 px 转成 16B, 按目标 32B 行内偏移放到低/高半.
                if (blit_line_dst[4]) begin
                    if (w >= 4) begin
                        blit_line_data[w] <= {argb_to_565(raw[2*(w-4)+1][23:0]),
                                              argb_to_565(raw[2*(w-4)][23:0])};
                        blit_line_strb[w] <= 4'hf;
                    end else begin
                        blit_line_data[w] <= 32'h0;
                        blit_line_strb[w] <= 4'h0;
                    end
                end else begin
                    if (w < 4) begin
                        blit_line_data[w] <= {argb_to_565(raw[2*w+1][23:0]),
                                              argb_to_565(raw[2*w][23:0])};
                        blit_line_strb[w] <= 4'hf;
                    end else begin
                        blit_line_data[w] <= 32'h0;
                        blit_line_strb[w] <= 4'h0;
                    end
                end
            end else if (blit_line_conv == 2'd2) begin
                // RGB565 -> ARGB: 从 32B 源行的低/高 16B 取 8 个 565 像素.
                blit_line_data[w] <= rgb565_to_argb(
                    raw[{blit_line_src[4], 2'b00} + 3'(w/2)][(w % 2) * 16 +: 16]);
                blit_line_strb[w] <= 4'hf;
            end else begin
                blit_line_data[w] <= rev[w];
                if (!b_ckey_en) begin
                    blit_line_strb[w] <= 4'hf;
                end else if (fb_format == 8'd1) begin
                    blit_line_strb[w][1:0] <= (rev[w][15:0] == b_colkey[15:0]) ? 2'b00 : 2'b11;
                    blit_line_strb[w][3:2] <= (rev[w][31:16] == b_colkey[15:0]) ? 2'b00 : 2'b11;
                end else begin
                    blit_line_strb[w] <= (rev[w] == b_colkey) ? 4'h0 : 4'hf;
                end
            end
        end
    endtask

    // FILL 行快路径: 一行 32B(ARGB:8 px, RGB565:16 px) 一次提交给 ROP.
    always_comb begin
        line_wr_valid = (state == S_FILL_LINE) || (state == S_BLIT_LINE_WRITE);
        line_wr_line  = (state == S_BLIT_LINE_WRITE) ? blit_line_dst[31:5]
                                                    : fill_line_addr[31:5];
        line_wr_strb  = (state == S_BLIT_LINE_WRITE) ? blit_line_strb : '0;
        for (int w = 0; w < 8; w++) begin
            line_wr_data[w] = (state == S_BLIT_LINE_WRITE) ? blit_line_data[w]
                            : ((fill_format == 8'd1)
                               ? {fill_color[15:0], fill_color[15:0]}
                               : fill_color);
            if (state != S_BLIT_LINE_WRITE) begin
                for (int b = 0; b < 4; b++) begin
                    line_wr_strb[w][b] =
                        ((4*w + b) >= fill_off32) &&
                        ((4*w + b) < (fill_off32 + ((fill_bytes_left < (32 - fill_off32))
                                                        ? fill_bytes_left
                                                        : (32 - fill_off32))));
                end
            end
        end
    end



    always_comb begin
        rop_flush = (state == S_FILL_FLUSH) || (state == S_BLIT_ROW_FLUSH) ||
                    (state == S_BLIT_FLUSH) ||
                    (state == S_DRAW_FLUSH) || (state == S_FLUSH);
    end

    always_comb begin
        status[0] = (state == S_COLLECT) || (state == S_EXEC_SET) ||
                    (state == S_EXEC_FILL) || (state == S_FILL_PIX) ||
                    (state == S_FILL_LINE) || (state == S_FILL_TGT) || (state == S_FILL_BLEND) ||
                    (state == S_FILL_FLUSH) || (state == S_EXEC_BLIT) ||
                    (state == S_BLIT_FETCH) || (state == S_BLIT_WAIT) ||
                    (state == S_BLIT_TGT) || (state == S_BLIT_WRITE) ||
                    (state == S_BLIT_BLEND) || (state == S_BLIT_ADV) ||
                    (state == S_BLIT_LINE_FETCH) || (state == S_BLIT_LINE_WRITE) ||
                    (state == S_BLIT_FLUSH) ||
                    (state == S_EXEC_DRAW) || (state == S_DRAW_VTX) ||
                    (state == S_DRAW_VTX_WAIT) || (state == S_DRAW_SETUP) ||
                    (state == S_DRAW_PIX) || (state == S_DRAW_TGT) ||
                    (state == S_DRAW_WRITE) || (state == S_DRAW_BLEND) ||
                    (state == S_DRAW_ADV) || (state == S_DRAW_NEXT) ||
                    (state == S_DRAW_FLUSH) || (state == S_FLUSH);
        status[1] = (state == S_DONE);
        status[2] = (state == S_ERROR) || (error_q != 32'h0);
    end

    assign error = error_q[3:0];

    // 正常像素完成后直接推进, 省掉每个像素一次 S_BLIT_ADV 空拍。
    task automatic blit_advance;
        if (blit_cx == (blit_w - 32'd1)) begin
            if (blit_cy == (blit_h - 32'd1)) begin
                state <= S_BLIT_FLUSH;
            end else if (blit_row_flush_en) begin
                state <= S_BLIT_ROW_FLUSH;
            end else begin
                blit_cx      <= 32'h0;
                blit_cy      <= blit_cy + 32'd1;
                blit_row_dst <= blit_row_dst + stride_eff32;
                blit_row_src <= blit_row_src + blit_src_row_step;
                blit_cur_dst <= blit_row_dst + stride_eff32;
                blit_cur_src <= blit_row_src + blit_src_row_step;
                state        <= S_BLIT_FETCH;
            end
        end else begin
            blit_cx      <= blit_cx + 32'd1;
            blit_cur_dst <= blit_cur_dst + blit_dbpp;
            blit_cur_src <= blit_cur_src + blit_src_step;
            state        <= S_BLIT_FETCH;
        end
    endtask

    task automatic draw_advance;
        if (d_px == d_bx1) begin
            if (d_py == d_by1) begin
                state <= S_DRAW_NEXT;
            end else begin
                d_px <= d_bx0;
                d_py <= d_py + 32'd1;
                d_row_e0 <= d_row_e0 + d_dx0;
                d_row_e1 <= d_row_e1 + d_dx1;
                d_row_e2 <= d_row_e2 + d_dx2;
                d_e0 <= d_row_e0 + d_dx0;
                d_e1 <= d_row_e1 + d_dx1;
                d_e2 <= d_row_e2 + d_dx2;
                state <= S_DRAW_PIX;
            end
        end else begin
            d_px <= d_px + 32'd1;
            d_e0 <= d_e0 - d_dy0;
            d_e1 <= d_e1 - d_dy1;
            d_e2 <= d_e2 - d_dy2;
            state <= S_DRAW_PIX;
        end
    endtask

    // ------------------------------------------------------------------
    // 主 FSM
    // ------------------------------------------------------------------
    always_ff @(posedge clk) begin
        if (rst) begin
            state       <= S_IDLE;
            op_q        <= 8'h0;
            len_q       <= 16'h0;
            expected    <= 4'h0;
            param_cnt   <= 4'h0;
            unsupported <= 1'b0;
            error_q     <= 32'h0;
            fill_color  <= 32'h0;
            fill_format <= 8'h0;
            fill_x0 <= 32'h0;
            fill_x1 <= 32'h0;
            fill_y1 <= 32'h0;
            cur_x   <= 32'h0;
            cur_y   <= 32'h0;
            row_addr <= 32'h0;
            cur_addr <= 32'h0;
            blit_x <= 32'h0;
            blit_y <= 32'h0;
            blit_w <= 32'h0;
            blit_h <= 32'h0;
            blit_row_flush_en <= 1'b0;
            blit_colkey <= 32'h0;
            blit_dbpp <= 32'd4;
            blit_src_step <= 32'd4;
            blit_src_row_step <= 32'h0;
            blit_ckey_en <= 1'b0;
            blit_sfmt <= 8'h0;
            blit_cx <= 32'h0;
            blit_cy <= 32'h0;
            blit_row_dst <= 32'h0;
            blit_row_src <= 32'h0;
            blit_cur_dst <= 32'h0;
            blit_cur_src <= 32'h0;
            blit_sbits <= 32'h0;
            d_vtx_addr <= 32'h0;
            d_tri_left <= 32'h0;
            d_word_idx <= 16'h0;
            d_px       <= 32'h0;
            d_py       <= 32'h0;
            blend_q   <= 2'h0;
            tgt_addr  <= 32'h0;
            tgt_word  <= 32'h0;
            for (int i = 0; i < 8; i++) param_mem[i] <= 32'h0;
            for (int i = 0; i < 18; i++) vbuf[i] <= 32'h0;
        end else begin
            if (err_clr) begin
                if (state == S_ERROR) state <= S_IDLE;
                error_q <= 32'h0;
            end

            if (cmd_valid && cmd_ready) begin
                op_q        <= cmd_opcode;
                len_q       <= cmd_len;
                param_cnt   <= 4'h0;
                unsupported <= 1'b0;
                error_q     <= 32'h0;

                if (cmd_len < 16'd2) begin
                    error_q <= {28'h0, ERR_BAD_PARAM};
                    state   <= S_ERROR;
                end else begin
                    unique case (cmd_opcode)
                        OP_FILL: begin
                            if (cmd_len == 16'd6) begin
                                expected <= 4'd4;
                                state    <= S_COLLECT;
                            end else begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end
                        end
                        OP_SET_REG: begin
                            if (cmd_len == 16'd4) begin
                                expected <= 4'd2;
                                state    <= S_COLLECT;
                            end else begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end
                        end
                        OP_FLUSH: begin
                            if (cmd_len == 16'd2) state <= S_FLUSH;
                            else begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end
                        end
                        OP_BLIT: begin
                            if (cmd_len == 16'd9) begin
                                expected <= 4'd7;
                                state    <= S_COLLECT;
                            end else begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end
                        end
                        OP_DRAW: begin
                            if (cmd_len == 16'd8) begin
                                expected <= 4'd6;
                                state    <= S_COLLECT;
                            end else begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end
                        end
                        8'h15, 8'h16, 8'h17: begin
                            if (cmd_len == 16'd2 || cmd_len > 16'd18) begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end else begin
                                unsupported <= 1'b1;
                                expected    <= cmd_len[3:0] - 4'd2;
                                state       <= S_COLLECT;
                            end
                        end
                        default: begin
                            if (cmd_len == 16'd2 || cmd_len > 16'd18) begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end else begin
                                unsupported <= 1'b1;
                                expected    <= cmd_len[3:0] - 4'd2;
                                state       <= S_COLLECT;
                            end
                        end
                    endcase
                end
            end else begin
                unique case (state)
                    S_IDLE: ;
                    S_COLLECT: begin
                        if (cmd_wvalid) begin
                            if (cmd_wlast && (param_cnt != (expected - 4'd1))) begin
                                error_q <= {28'h0, ERR_BAD_PARAM};
                                state   <= S_ERROR;
                            end else begin
                                if (!unsupported && param_cnt < 4'd8)
                                    param_mem[param_cnt[2:0]] <= cmd_wdata;
                                if (param_cnt == (expected - 4'd1)) begin
                                    if (unsupported) begin
                                        error_q <= {28'h0, ERR_BAD_PARAM};
                                        state   <= S_ERROR;
                                    end else if (op_q == OP_FILL) begin
                                        state <= S_EXEC_FILL;
                                    end else if (op_q == OP_BLIT) begin
                                        state <= S_EXEC_BLIT;
                                    end else if (op_q == OP_DRAW) begin
                                        state <= S_EXEC_DRAW;
                                    end else if (op_q == OP_SET_REG) begin
                                        state <= S_EXEC_SET;
                                    end else begin
                                        error_q <= {28'h0, ERR_BAD_PARAM};
                                        state   <= S_ERROR;
                                    end
                                end else begin
                                    param_cnt <= param_cnt + 4'd1;
                                end
                            end
                        end
                    end
                    S_EXEC_SET: begin
                        if (param_mem[0][31:16] != 16'h0) begin
                            error_q <= {28'h0, ERR_BAD_REG};  // reg_off[31:16] 保留位
                            state   <= S_ERROR;
                        end else if (regs_wr_ok) state <= S_DONE;
                        else begin
                            error_q <= {28'h0, regs_wr_err};
                            state   <= S_ERROR;
                        end
                    end
                    S_EXEC_FILL: begin
                        if (fill_err != ERR_NONE) begin
                            error_q <= {28'h0, fill_err};
                            state   <= S_ERROR;
                        end else begin
                            fill_color  <= param_mem[1];
                            fill_format <= fb_format;
                            blend_q     <= blend_mode;
                            fill_x0     <= clip_x0;
                            fill_x1     <= clip_x1;
                            fill_y1     <= clip_y1;
                            cur_x       <= clip_x0;
                            cur_y       <= clip_y0;
                            row_addr    <= row_init;
                            cur_addr    <= row_init;
                            fill_row_bytes    <= (clip_x1 - clip_x0) * bpp_bytes;
                            fill_bytes_left   <= (clip_x1 - clip_x0) * bpp_bytes;
                            fill_line_off     <= row_init[4:0];
                            fill_line_addr    <= row_init & 32'hffff_ffe0;
                            fill_line_left    <= ({27'h0, row_init[4:0]} +
                                                  (clip_x1 - clip_x0) * bpp_bytes + 32'd31) >> 5;
                            // 注意非阻塞赋值: 这里必须用组合条件判分支, 不能读刚写的 fill_fast.
                            if (fill_has_pixels && (blend_mode == 2'h0))
                                state <= S_FILL_LINE;
                            else if (fill_has_pixels) state <= S_FILL_PIX;
                            else                      state <= S_FILL_FLUSH;
                        end
                    end
                    S_EXEC_BLIT: begin
                        if (b_err != ERR_NONE) begin
                            error_q <= {28'h0, b_err};
                            state   <= S_ERROR;
                        end else begin
                            blit_x            <= b_x;
                            blit_y            <= b_y;
                            blit_w            <= b_w;
                            blit_h            <= b_h;
                            blit_colkey       <= b_colkey;
                            blit_dbpp         <= b_dbpp;
                            blit_src_step     <= b_fx ? (32'h0 - b_sbpp) : b_sbpp;
                            blit_src_row_step <= b_fy ? (32'h0 - b_sstride_eff)
                                                      : b_sstride_eff;
                            blit_ckey_en      <= b_ckey_en;
                            blit_row_flush_en <= (b_dst[4:0] != 5'h0);
                            blit_sfmt         <= b_sfmt;
                            blend_q           <= blend_mode;
                            blit_cx           <= 32'h0;
                            blit_cy           <= 32'h0;
                            blit_row_dst      <= b_dst;
                            blit_row_src      <= b_src_start;
                            blit_cur_dst      <= b_dst;
                            blit_cur_src      <= b_src_start;
                            blit_sbits        <= 32'h0;
                            blit_line_src     <= (b_fy ? (b_src + (b_h - 32'd1) * b_sstride_eff) : b_src)
                                                   + (b_fx ? ((b_w / fill_lpx) - 32'd1) * 32'd32 : 32'd0);
                            blit_line_dst     <= b_dst;
                            blit_line_per_row <= b_w / (((b_sfmt == 8'd1) && (fb_format == 8'd1))
                                                        ? 32'd16 : 32'd8);
                            blit_line_left    <= b_w / (((b_sfmt == 8'd1) && (fb_format == 8'd1))
                                                        ? 32'd16 : 32'd8);
                            blit_line_y       <= 32'd0;
                            blit_line_conv    <= (b_sfmt == 8'd0) && (fb_format == 8'd1) &&
                                                 !b_fx && !b_ckey_en ? 2'd1 :
                                                 ((b_sfmt == 8'd1) && (fb_format == 8'd0) &&
                                                  !b_fx && !b_ckey_en ? 2'd2 : 2'd0);
                            blit_line_dst_step<= ((b_sfmt == 8'd0) && (fb_format == 8'd1))
                                                 ? 32'd16 : 32'd32;
                            blit_line_src_step<= ((b_sfmt == 8'd1) && (fb_format == 8'd0))
                                                 ? 32'd16 : 32'd32;
                            blit_pf_pending   <= 1'b0;
                            blit_pf_valid     <= 1'b0;
                            if (b_has_pixels && (blend_mode == 2'h0) &&
                                ((b_sfmt == fb_format) ||
                                 ((b_sfmt == 8'd0) && (fb_format == 8'd1) && !b_fx && !b_ckey_en) ||
                                 ((b_sfmt == 8'd1) && (fb_format == 8'd0) && !b_fx && !b_ckey_en)) &&
                                ((b_x % (((b_sfmt == 8'd1) && (fb_format == 8'd1))
                                         ? 32'd16 : 32'd8)) == 32'd0) &&
                                ((b_w % (((b_sfmt == 8'd1) && (fb_format == 8'd1))
                                         ? 32'd16 : 32'd8)) == 32'd0) &&
                                (b_src[4:0] == 5'h0) && (b_dst[4:0] == 5'h0) &&
                                (b_sstride_eff[4:0] == 5'h0) &&
                                (stride_eff32[4:0] == 5'h0) && !scissor_en)
                                state <= S_BLIT_LINE_FETCH;
                            else if (b_has_pixels) state <= S_BLIT_FETCH;
                            else                   state <= S_BLIT_FLUSH;
                        end
                    end
                    S_EXEC_DRAW: begin
                        if (d_err != ERR_NONE) begin
                            error_q <= {28'h0, d_err};
                            state   <= S_ERROR;
                        end else begin
                            d_vtx_addr <= param_mem[0];
                            d_tri_left <= param_mem[1];
                            d_word_idx <= 16'h0;
                            blend_q    <= blend_mode;
                            state      <= S_DRAW_VTX;
                        end
                    end
                    S_DRAW_VTX: begin
                        if (fetch_ready) state <= S_DRAW_VTX_WAIT;
                    end
                    S_DRAW_VTX_WAIT: begin
                        if (fetch_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (fetch_rsp_valid) begin
                            // 顶点按 32B 行取回；行内偏移不一定为 0，按实际 off 搬.
                            for (int i = 0; i < 8; i++) begin
                                if ((16'(i) < {12'h0, d_copy_cnt}) &&
                                    ((d_word_idx + 16'(i)) < 16'd18))
                                    vbuf[d_word_idx[4:0] + 5'(i)] <=
                                        fetch_line_data[d_line_off + 3'(i)];
                            end
                            if ((d_word_idx + {12'h0, d_copy_cnt}) >= 16'd18) begin
                                state <= S_DRAW_SETUP;
                            end else begin
                                d_word_idx <= d_word_idx + {12'h0, d_copy_cnt};
                                state      <= S_DRAW_VTX;
                            end
                        end
                    end
                    S_DRAW_SETUP: begin
                        if (!d_bbox_valid || d_area == 64'sd0) begin
                            state <= S_DRAW_NEXT;
                        end else begin
                            d_px <= d_bx0;
                            d_py <= d_by0;
                            d_row_e0 <= d_sgn * edge64(d_x0, d_y0, d_x1, d_y1,
                                                       d_bx0 * 32'sd65536 + 32'sd32768,
                                                       d_by0 * 32'sd65536 + 32'sd32768);
                            d_row_e1 <= d_sgn * edge64(d_x1, d_y1, d_x2, d_y2,
                                                       d_bx0 * 32'sd65536 + 32'sd32768,
                                                       d_by0 * 32'sd65536 + 32'sd32768);
                            d_row_e2 <= d_sgn * edge64(d_x2, d_y2, d_x0, d_y0,
                                                       d_bx0 * 32'sd65536 + 32'sd32768,
                                                       d_by0 * 32'sd65536 + 32'sd32768);
                            d_e0 <= d_sgn * edge64(d_x0, d_y0, d_x1, d_y1,
                                                   d_bx0 * 32'sd65536 + 32'sd32768,
                                                   d_by0 * 32'sd65536 + 32'sd32768);
                            d_e1 <= d_sgn * edge64(d_x1, d_y1, d_x2, d_y2,
                                                   d_bx0 * 32'sd65536 + 32'sd32768,
                                                   d_by0 * 32'sd65536 + 32'sd32768);
                            d_e2 <= d_sgn * edge64(d_x2, d_y2, d_x0, d_y0,
                                                   d_bx0 * 32'sd65536 + 32'sd32768,
                                                   d_by0 * 32'sd65536 + 32'sd32768);
                            state <= S_DRAW_PIX;
                        end
                    end
                    S_DRAW_PIX: begin
                        if (!((d_e0 > 0) || ((d_e0 == 0) && d_tl0)) ||
                            !((d_e1 > 0) || ((d_e1 == 0) && d_tl1)) ||
                            !((d_e2 > 0) || ((d_e2 == 0) && d_tl2))) begin
                            draw_advance();
                        end else if (d_clip_en && (scissor_w != 16'h0) &&
                                     (scissor_h != 16'h0) &&
                                     ((d_px < d_sx) || (d_px >= d_sx + d_sw) ||
                                      (d_py < d_sy) || (d_py >= d_sy + d_sh))) begin
                            draw_advance();
                        end else if (blend_q != 2'h0) begin
                            tgt_addr <= d_cur_addr;
                            state    <= S_DRAW_TGT;
                        end else begin
                            state <= S_DRAW_WRITE;
                        end
                    end
                    S_DRAW_TGT: begin
                        if (tgt_rd_full) begin
                            tgt_word <= rop_rd_data;
                            state    <= S_DRAW_BLEND;
                        end else if (fetch_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (fetch_rsp_valid) begin
                            tgt_word <= (fetch_rsp_data & ~tgt_merge_mask) |
                                        (rop_rd_data & tgt_merge_mask);
                            state    <= S_DRAW_BLEND;
                        end
                    end
                    S_DRAW_WRITE: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_wr_ready) begin
                            draw_advance();
                        end
                    end
                    S_DRAW_BLEND: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_wr_ready) begin
                            draw_advance();
                        end
                    end
                    S_DRAW_ADV: begin
                        draw_advance();
                    end
                    S_DRAW_NEXT: begin
                        if (d_tri_left > 32'd3) begin
                            d_vtx_addr <= d_vtx_addr + 32'd72;
                            d_tri_left <= d_tri_left - 32'd3;
                            d_word_idx <= 16'h0;
                            state      <= S_DRAW_VTX;
                        end else begin
                            state <= S_DRAW_FLUSH;
                        end
                    end
                    S_DRAW_FLUSH: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_flush_done) begin
                            state <= S_DONE;
                        end
                    end
                    S_BLIT_FETCH: begin
                        if (!b_in_scissor) begin
                            state <= S_BLIT_ADV;
                        end else if (fetch_hit) begin
                            blit_sbits <= fetch_sbits;
                            if (fetch_ckey_hit) begin
                                state <= S_BLIT_ADV;
                            end else if (blend_q != 2'h0) begin
                                tgt_addr <= blit_cur_dst;
                                state    <= S_BLIT_TGT;
                            end else begin
                                state <= S_BLIT_WRITE;
                            end
                        end else if (fetch_ready) begin
                            state <= S_BLIT_WAIT;
                        end
                    end
                    S_BLIT_WAIT: begin
                        if (fetch_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (fetch_rsp_valid) begin
                            blit_sbits <= fetch_sbits;
                            if (fetch_ckey_hit) begin
                                state <= S_BLIT_ADV;
                            end else if (blend_q != 2'h0) begin
                                tgt_addr <= blit_cur_dst;
                                state    <= S_BLIT_TGT;
                            end else begin
                                state <= S_BLIT_WRITE;
                            end
                        end
                    end
                    S_BLIT_TGT: begin
                        if (tgt_rd_full) begin
                            tgt_word <= rop_rd_data;
                            state    <= S_BLIT_BLEND;
                        end else if (fetch_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (fetch_rsp_valid) begin
                            tgt_word <= (fetch_rsp_data & ~tgt_merge_mask) |
                                        (rop_rd_data & tgt_merge_mask);
                            state    <= S_BLIT_BLEND;
                        end
                    end
                    S_BLIT_WRITE: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_wr_ready) begin
                            blit_advance();
                        end
                    end
                    S_BLIT_BLEND: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_wr_ready) begin
                            blit_advance();
                        end
                    end
                    S_BLIT_ADV: begin
                        blit_advance();
                    end
                    S_BLIT_ROW_FLUSH: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_flush_done) begin
                            blit_cx      <= 32'h0;
                            blit_cy      <= blit_cy + 32'd1;
                            blit_row_dst <= blit_row_dst + stride_eff32;
                            blit_row_src <= blit_row_src + blit_src_row_step;
                            blit_cur_dst <= blit_row_dst + stride_eff32;
                            blit_cur_src <= blit_row_src + blit_src_row_step;
                            state        <= S_BLIT_FETCH;
                        end
                    end
                    S_BLIT_LINE_FETCH: begin
                        if (blit_pf_valid && (blit_pf_addr == blit_line_src)) begin
                            blit_line_load(blit_pf_data);
                            blit_pf_valid <= 1'b0;
                            state         <= S_BLIT_LINE_WRITE;
                        end else if (blit_pf_valid) begin
                            // 预取地址与当前段不一致: 丢弃, 下一拍重新请求.
                            blit_pf_valid <= 1'b0;
                        end else if (fetch_rsp_valid) begin
                            if (fetch_err) begin
                                error_q <= {28'h0, ERR_BUS_ERROR};
                                state   <= S_ERROR;
                            end else begin
                                blit_line_load(fetch_line_data);
                                blit_pf_pending <= 1'b0;
                                state           <= S_BLIT_LINE_WRITE;
                            end
                        end
                    end
                    S_BLIT_LINE_WRITE: begin
                        if (fetch_req && fetch_ready) begin
                            blit_pf_pending  <= 1'b1;
                            blit_pf_req_addr <= blit_next_src;
                        end
                        if (fetch_rsp_valid) begin
                            if (fetch_err) begin
                                error_q <= {28'h0, ERR_BUS_ERROR};
                                state   <= S_ERROR;
                            end else begin
                                blit_pf_data  <= fetch_line_data;
                                blit_pf_addr  <= blit_pf_req_addr;
                                blit_pf_valid <= 1'b1;
                                blit_pf_pending <= 1'b0;
                            end
                        end
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (line_wr_ready) begin
                            if (blit_line_left == 32'd1) begin
                                if (blit_line_y == (b_h - 32'd1)) begin
                                    state <= S_BLIT_FLUSH;
                                end else begin
                                    blit_line_y   <= blit_line_y + 32'd1;
                                    blit_line_src <= blit_line_src + (b_fy ? -b_sstride_eff : b_sstride_eff)
                                                   + (b_fx ? (blit_line_per_row - 32'd1) * blit_line_src_step
                                                           : (32'd0 - (blit_line_per_row - 32'd1) * blit_line_src_step));
                                    blit_line_dst <= blit_line_dst + stride_eff32
                                                   - (blit_line_per_row - 32'd1) * blit_line_dst_step;
                                    blit_line_left<= blit_line_per_row;
                                    state         <= S_BLIT_LINE_FETCH;
                                end
                            end else begin
                                blit_line_src  <= blit_line_src + (b_fx ? -blit_line_src_step : blit_line_src_step);
                                blit_line_dst  <= blit_line_dst + blit_line_dst_step;
                                blit_line_left <= blit_line_left - 32'd1;
                                state          <= S_BLIT_LINE_FETCH;
                            end
                        end
                    end
                    S_BLIT_FLUSH: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_flush_done) begin
                            state <= S_DONE;
                        end
                    end
                    S_FILL_LINE: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (line_wr_ready) begin
                            if (fill_line_left == 32'd1) begin
                                if (cur_y == (fill_y1 - 32'd1)) begin
                                    state <= S_FILL_FLUSH;
                                end else begin
                                    cur_y         <= cur_y + 32'd1;
                                    row_addr      <= row_addr + stride_eff32;
                                    fill_line_addr<= fill_next_row & 32'hffff_ffe0;
                                    fill_line_off <= fill_next_row[4:0];
                                    fill_bytes_left <= fill_row_bytes;
                                    fill_line_left<= ({27'h0, fill_next_row[4:0]} +
                                                      fill_row_bytes + 32'd31) >> 5;
                                end
                            end else if (fill_bytes_left <= (32 - fill_off32)) begin
                                if (cur_y == (fill_y1 - 32'd1)) begin
                                    state <= S_FILL_FLUSH;
                                end else begin
                                    cur_y         <= cur_y + 32'd1;
                                    row_addr      <= row_addr + stride_eff32;
                                    fill_line_addr<= fill_next_row & 32'hffff_ffe0;
                                    fill_line_off <= fill_next_row[4:0];
                                    fill_bytes_left <= fill_row_bytes;
                                    fill_line_left<= ({27'h0, fill_next_row[4:0]} +
                                                      fill_row_bytes + 32'd31) >> 5;
                                end
                            end else begin
                                fill_line_addr <= fill_line_addr + 32'd32;
                                fill_bytes_left <= fill_bytes_left - (32 - fill_off32);
                                fill_line_off  <= 5'h0;
                                fill_line_left <= fill_line_left - 32'd1;
                            end
                        end
                    end
                    S_FILL_PIX: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (blend_q != 2'h0) begin
                            tgt_addr <= cur_addr;
                            state    <= S_FILL_TGT;
                        end else if (rop_wr_ready) begin
                            if (cur_x == (fill_x1 - 32'd1)) begin
                                if (cur_y == (fill_y1 - 32'd1)) begin
                                    state <= S_FILL_FLUSH;
                                end else begin
                                    cur_x    <= fill_x0;
                                    cur_y    <= cur_y + 32'd1;
                                    row_addr <= row_addr + stride_eff32;
                                    cur_addr <= row_addr + stride_eff32;
                                end
                            end else begin
                                cur_x    <= cur_x + 32'd1;
                                cur_addr <= cur_addr + bpp_bytes;
                            end
                        end
                    end
                    S_FILL_TGT: begin
                        if (tgt_rd_full) begin
                            tgt_word <= rop_rd_data;
                            state    <= S_FILL_BLEND;
                        end else if (fetch_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (fetch_rsp_valid) begin
                            tgt_word <= (fetch_rsp_data & ~tgt_merge_mask) |
                                        (rop_rd_data & tgt_merge_mask);
                            state    <= S_FILL_BLEND;
                        end
                    end
                    S_FILL_BLEND: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_wr_ready) begin
                            if (cur_x == (fill_x1 - 32'd1)) begin
                                if (cur_y == (fill_y1 - 32'd1)) begin
                                    state <= S_FILL_FLUSH;
                                end else begin
                                    cur_x    <= fill_x0;
                                    cur_y    <= cur_y + 32'd1;
                                    row_addr <= row_addr + stride_eff32;
                                    cur_addr <= row_addr + stride_eff32;
                                end
                            end else begin
                                cur_x    <= cur_x + 32'd1;
                                cur_addr <= cur_addr + bpp_bytes;
                            end
                        end
                    end
                    S_FILL_FLUSH, S_FLUSH: begin
                        if (rop_err) begin
                            error_q <= {28'h0, ERR_BUS_ERROR};
                            state   <= S_ERROR;
                        end else if (rop_flush_done) begin
                            state <= S_DONE;
                        end
                    end
                    S_DONE: ;
                    S_ERROR: ;
                    default: state <= S_IDLE;
                endcase
            end
        end
    end

    // 保持 len_q 被使用(调试/未来扩展), 避免 lint 误报。
    logic unused_len;
    assign unused_len = ^len_q;

endmodule
