`include "defines.vh"

module tiny_rect (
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
    input  wire [31:0] fb_base,        // CP 侧带: 帧缓冲窗口基址(只读)
    output logic [3:0] rop_max_used,   // 调试/验证: ROP 最大同时驻留行数
    output logic [1:0] rop_outstanding,// 调试/验证: 在飞 AXI 写事务数

    // AXI4 write master
    output logic        m_awvalid,
    input  wire         m_awready,
    output logic [31:0] m_awaddr,
    output logic [7:0]  m_awlen,
    output logic [2:0]  m_awsize,
    output logic [1:0]  m_awburst,

    output logic        m_wvalid,
    input  wire         m_wready,
    output logic [64-1:0]   m_wdata,
    output logic [64/8-1:0] m_wstrb,
    output logic        m_wlast,

    input  wire         m_bvalid,
    output logic        m_bready,
    input  wire [1:0]   m_bresp,

    // AXI4 read master(BLIT 源像素)
    output logic        m_arvalid,
    input  wire         m_arready,
    output logic [31:0] m_araddr,
    output logic [7:0]  m_arlen,
    output logic [2:0]  m_arsize,
    output logic [1:0]  m_arburst,

    input  wire         m_rvalid,
    output logic        m_rready,
    input  wire [64-1:0] m_rdata,
    input  wire [1:0]   m_rresp,
    input  wire         m_rlast
);

    // FPGA display profile. Direct ARGB8888 copy/fill with byte strobes,
    // no cache or speculative reads. Destination is the first pixel address.
    typedef enum logic [3:0] {IDLE, COLLECT, CHECK, AR, R, AW, W, B, DONE, FAULT} state_t;
    state_t state;
    logic [7:0] op;
    logic [2:0] index;
    logic [31:0] p [0:6];
    logic [15:0] width, height, stride, remaining, rows;
    logic [31:0] src, dst, src_row, dst_row;
    logic [63:0] pixels;
    wire copy = op == `CMD_2D_BLIT;
    wire [31:0] xy = copy ? p[3] : p[2];
    wire [31:0] wh = copy ? p[4] : p[3];
    wire [15:0] w = wh[15:0];
    wire [15:0] h = wh[31:16];
    wire [31:0] dest = copy ? p[1] : p[0];
    wire [15:0] ds = stride == 0 ? width << 2 : stride;
    wire [15:0] ss = p[2][15:0] == 0 ? w << 2 : p[2][15:0];
    wire [15:0] last_row = h - 1'b1;
    wire [32:0] src_end = {1'b0,p[0]} + last_row*ss + {15'b0,w,2'b0};
    wire [32:0] dst_end = {1'b0,dest} + last_row*ds + {15'b0,w,2'b0};
    wire [32:0] fb_end = {1'b0,fb_base} + height*ds;
    wire pair = remaining >= 2 && !dst[2] && (!copy || !src[2]);
    wire [15:0] count = pair ? 2 : 1;
    wire [31:0] step_bytes = pair ? 8 : 4;
    wire [31:0] single_pixel = copy ? (src[2] ? pixels[63:32] : pixels[31:0]) : p[1];
    assign cmd_ready = state == IDLE || state == DONE || state == COLLECT;
    assign status = {state == FAULT, state == DONE,
                     state != IDLE && state != DONE && state != FAULT};
    assign rop_outstanding = {1'b0, state == B};
    assign rop_max_used = 0;
    assign m_awvalid = state == AW;
    assign m_awaddr = {dst[31:3], 3'b0};
    assign m_awlen = 0;
    assign m_awsize = 3;
    assign m_awburst = 1;
    assign m_wvalid = state == W;
    assign m_wdata = pair && copy ? pixels : {2{single_pixel}};
    assign m_wstrb = pair ? 8'hff : dst[2] ? 8'hf0 : 8'h0f;
    assign m_wlast = 1;
    assign m_bready = state == B;
    assign m_arvalid = state == AR;
    assign m_araddr = {src[31:3], 3'b0};
    assign m_arlen = 0;
    assign m_arsize = 3;
    assign m_arburst = 1;
    assign m_rready = state == R;

    logic [3:0] problem;
    always_comb begin
        problem = 0;
        if (width == 0 || height == 0) problem = `GFXERR_BAD_FORMAT;
        else if (w == 0 || h == 0 || (copy && (|p[5] || |p[2][31:16])))
            problem = `GFXERR_BAD_PARAM;
        else if (|dest[1:0] || (copy && (|p[0][1:0] || |ss[1:0])))
            problem = `GFXERR_BAD_ALIGN;
        else if (ds < (width << 2)) problem = `GFXERR_BAD_REG;
        else if ({1'b0,xy[15:0]} + w > {1'b0,width} ||
                 {1'b0,xy[31:16]} + h > {1'b0,height} ||
                 dest < fb_base || dst_end > fb_end || dst_end > 33'h100000000 ||
                 (copy && (p[0] < `MMIO_END || src_end > 33'h100000000)))
            problem = `GFXERR_OUT_OF_RANGE;
        else if (copy && (ss < (w << 2) ||
                 ({1'b0,p[0]} < dst_end && {1'b0,dest} < src_end)))
            problem = `GFXERR_BAD_PARAM;
    end

    task automatic fail(input logic [3:0] reason);
        state <= FAULT;
        error <= reason;
    endtask
    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            width <= 0;
            height <= 0;
            stride <= 0;
            error <= 0;
        end else case (state)
            IDLE, DONE: if (cmd_valid) begin
                op <= cmd_opcode;
                index <= 0;
                if (cmd_opcode == `CMD_2D_FLUSH && cmd_len == 2) state <= DONE;
                else if ((cmd_opcode == `CMD_2D_FILL && cmd_len == 6) ||
                         (cmd_opcode == `CMD_2D_BLIT && cmd_len == 9) ||
                         (cmd_opcode == `CMD_2D_SET_REG && cmd_len == 4)) state <= COLLECT;
                else fail(`GFXERR_BAD_PARAM);
            end
            COLLECT: if (cmd_wvalid) begin
                p[index] <= cmd_wdata;
                index <= index + 1'b1;
                if (cmd_wlast != (index == (copy ? 6 : op == `CMD_2D_FILL ? 3 : 1)))
                    fail(`GFXERR_BAD_PARAM);
                else if (cmd_wlast) state <= CHECK;
            end
            CHECK: if (op == `CMD_2D_SET_REG) begin
                state <= DONE;
                case (p[0])
                    0,4: if (p[1] == 0 || p[1] > 4096) fail(`GFXERR_BAD_REG);
                         else if (p[0] == 0) width <= p[1][15:0];
                         else height <= p[1][15:0];
                    8: if (|p[1][31:16] || |p[1][1:0] ||
                          (p[1] != 0 && p[1] < {14'b0,width,2'b0})) fail(`GFXERR_BAD_REG);
                       else stride <= p[1][15:0];
                    12: if (p[1] != 0) fail(`GFXERR_BAD_FORMAT);
                    16,20,24,28,32,40: if (p[1] != 0) fail(`GFXERR_BAD_REG);
                    default: fail(`GFXERR_BAD_REG);
                endcase
            end else if (problem != 0) fail(problem);
            else begin
                src <= p[0];
                src_row <= p[0];
                dst <= dest;
                dst_row <= dest;
                remaining <= w;
                rows <= h;
                state <= copy ? AR : AW;
            end
            AR: if (m_arready) state <= R;
            R: if (m_rvalid) begin
                pixels <= m_rdata;
                if (|m_rresp || !m_rlast) fail(`GFXERR_BUS_ERROR);
                else state <= AW;
            end
            AW: if (m_awready) state <= W;
            W: if (m_wready) state <= B;
            B: if (m_bvalid) begin
                if (|m_bresp) fail(`GFXERR_BUS_ERROR);
                else if (remaining == count && rows == 1) state <= DONE;
                else begin
                    state <= copy ? AR : AW;
                    if (remaining == count) begin
                        remaining <= w;
                        rows <= rows - 1'b1;
                        dst_row <= dst_row + 32'(ds);
                        dst <= dst_row + 32'(ds);
                        src_row <= src_row + 32'(ss);
                        src <= src_row + 32'(ss);
                    end else begin
                        remaining <= remaining - count;
                        dst <= dst + step_bytes;
                        src <= src + step_bytes;
                    end
                end
            end
            FAULT: if (err_clr) begin
                state <= IDLE;
                error <= 0;
            end
            default: fail(`GFXERR_BAD_PARAM);
        endcase
    end
endmodule
