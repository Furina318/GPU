`include "defines.vh"

module regfile (
    input  wire                 clk          ,
    input  wire                 valid        ,
    input  wire                 clear        ,

    input  wire [`CLOG_GPR-1:0] gpr_wr_addr  ,
    input  wire                 gpr_wr_en    ,
    input  wire [ `NUM_GPR-1:0] gpr_wr_data  ,
    input  wire [`CLOG_GPR-1:0] gpr_rs1_addr ,
    input  wire [`CLOG_GPR-1:0] gpr_rs2_addr ,
    input  wire [`CLOG_GPR-1:0] gpr_rs3_addr ,   // fma / imad 的第三个源
    output wire [ `NUM_GPR-1:0] gpr_rs1_data ,
    output wire [ `NUM_GPR-1:0] gpr_rs2_data ,
    output wire [ `NUM_GPR-1:0] gpr_rs3_data ,

    input  wire [`CLOG_PRED-1:0] pred_wr_addr,
    input  wire                  pred_wr_en  ,
    input  wire                  pred_wr_data,
    input  wire [`CLOG_PRED-1:0] pred_rd_addr,
    output wire                  pred_rd_data
);

    reg [31:0] gpr [ `NUM_GPR-1:0];
    logic [`NUM_PRED-1:0] pred;
    logic [`NUM_GPR-1:0] written;

    always_ff @(posedge clk) begin
        // ISA §3.1: invalidate the lane's registers on every launch.
        // Only the bitmap needs a clear port, not the data array.
        if (clear) begin
            written <= '0;
            pred <= '0;
        end else if (valid) begin
            if (gpr_wr_en && |gpr_wr_addr) begin
                gpr[gpr_wr_addr] <= gpr_wr_data;
                written[gpr_wr_addr] <= 1'b1;
            end
            if (pred_wr_en && |pred_wr_addr) begin
                pred[pred_wr_addr] <= pred_wr_data;
            end
        end
    end

    assign gpr_rs1_data = written[gpr_rs1_addr] ? gpr[gpr_rs1_addr]  : `NUM_GPR'(0);
    assign gpr_rs2_data = written[gpr_rs2_addr] ? gpr[gpr_rs2_addr]  : `NUM_GPR'(0);
    assign gpr_rs3_data = written[gpr_rs3_addr] ? gpr[gpr_rs3_addr]  : `NUM_GPR'(0);
    assign pred_rd_data = (|pred_rd_addr) ? pred[pred_rd_addr] : 1'b1;

endmodule
