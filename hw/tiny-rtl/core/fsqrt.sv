`include "fpu_config.vh"

/* verilator lint_off UNUSEDSIGNAL */
module fsqrt #(
    parameter ID_WIDTH = 5
)(
    input  wire                clk        ,
    input  wire                rst        ,

    input  wire                issue_valid,
    input  wire [ID_WIDTH-1:0] issue_id   ,
    input  wire [         2:0] rm         ,

    input  wire               s1_sign     ,
    input  wire signed [ 8:0] s1_exp      ,
    input  wire        [23:0] s1_sig      ,
    input  wire               s1_zero     ,
    input  wire               s1_inf      ,
    input  wire               s1_nan      ,
    input  wire               s1_snan     ,

    input  wire                flush      ,
    input  wire [ID_WIDTH-1:0] flush_id   ,

    // 单槽单元的反压: busy 期间 fstart 会被 ~busy 抑制，
    // 调用方必须据此拒发，否则请求被静默丢弃
    output wire                busy_o     ,

    // 写回握手: 仲裁器每拍只放行一个写回, 取走本单元结果的那一拍拉高 wb_ack。
    // 未获授权时 wb_valid 必须保持, 否则结果会被永久丢弃
    input  wire                wb_ack     ,

    output wire                wb_valid   ,
    output wire [ID_WIDTH-1:0] wb_id      ,
    output wire [        31:0] wb_result  ,
    output wire [         4:0] wb_fflags
);

    // Restoring integer square root of the normalized significand scaled
    // by 2^46. Each step consumes two input bits and appends one root bit.
    // No final trial squaring or chained DSPs are needed.
    logic [47:0] radicand;
    logic [23:0] root;
    logic [24:0] remainder;
    logic [4:0] steps;
    logic [7:0] exponent;
    logic [2:0] mode;
    logic busy, valid;
    logic [ID_WIDTH-1:0] tag;
    logic [31:0] result;
    logic [4:0] flags;
    wire [26:0] shifted = {remainder, radicand[47:46]};
    wire [26:0] trial = {1'b0,root,2'b01};
    wire [27:0] diff = {1'b0,shifted} - {1'b0,trial};
    wire take = !diff[27];
    wire inexact = |remainder;
    // (root + 0.5)^2 has a fractional part, so ties are impossible.
    wire round_up = mode == `RUP ? inexact :
                    (mode == `RNE || mode == `RMM) && remainder > {1'b0,root};
    wire [24:0] rounded = {1'b0,root} + 25'(round_up);
    wire [7:0] biased = 8'(($signed(s1_exp) >>> 1) + 9'sd127);
    assign busy_o = busy;
    assign wb_id = tag;
    assign wb_valid = valid;
    assign wb_result = result;
    assign wb_fflags = flags;

    always_ff @(posedge clk) begin
        if (rst || flush) begin
            busy <= 0;
            valid <= 0;
        end else if (valid) begin
            if (wb_ack) begin
                busy <= 0;
                valid <= 0;
            end
        end else if (!busy) begin
            if (issue_valid) begin
                busy <= 1;
                tag <= issue_id;
                if (s1_nan || s1_zero || s1_sign || s1_inf) begin
                    valid <= 1;
                    result <= s1_zero ? {s1_sign,31'b0} :
                              s1_nan || s1_sign ? 32'h7fc00000 : 32'h7f800000;
                    flags <= {s1_nan ? s1_snan : s1_sign && !s1_zero,4'b0};
                end else begin
                    radicand <= s1_exp[0] ? {s1_sig,24'b0} : {1'b0,s1_sig,23'b0};
                    mode <= rm;
                    exponent <= biased;
                    remainder <= 0;
                    root <= 0;
                    steps <= 24;
                end
            end
        end else if (steps != 0) begin
            root <= {root[22:0],take};
            remainder <= take ? diff[24:0] : shifted[24:0];
            radicand <= {radicand[45:0],2'b0};
            steps <= steps - 1'b1;
        end else begin
            result <= {1'b0,exponent + 8'(rounded[24]),rounded[22:0]};
            flags <= {4'b0,inexact};
            valid <= 1;
        end
    end
endmodule
/* verilator lint_on UNUSEDSIGNAL */
