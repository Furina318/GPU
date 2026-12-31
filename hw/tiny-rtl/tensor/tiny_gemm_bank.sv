// One 512-byte A row and one 512-byte B column. No reset on RAM data.
// A arrives as 32-bit words. Independent writes prevent Vivado from
// decomposing the dynamic half-word select into 64 single-bit memories.
module tiny_gemm_bank (
    input wire clk,
    input wire a_we,
    input wire [6:0] word_pos,
    input wire [63:0] beat,
    input wire b_we, wide_b, pack_b,
    input wire [8:0] pack_index,
    input wire [7:0] pack_data,
    input wire issue, bypass,
    input wire [31:0] prev_word,
    input wire [5:0] a_addr, b_addr,
    output wire [63:0] a_word, b_word
);
    (* ram_style = "block" *) logic [31:0] a_lo [0:63], a_hi [0:63];
    logic [31:0] lo_q, hi_q;
    always_ff @(posedge clk) begin
        if (a_we && !word_pos[0]) a_lo[word_pos[6:1]] <= beat[31:0];
        if (a_we &&  word_pos[0]) a_hi[word_pos[6:1]] <= beat[31:0];
        if (issue) begin
            lo_q <= a_lo[a_addr];
            hi_q <= a_hi[a_addr];
        end
    end
    assign a_word = {hi_q, lo_q};

    // Normal B writes one byte, transposed B writes four or eight bytes.
    // All byte lanes see the same write address and static byte boundaries.
    (* ram_style = "block" *) logic [63:0] b_mem [0:63];
    wire [5:0] b_addr_w = pack_b ? pack_index[8:3] : word_pos[6:1];
    wire [7:0] be = pack_b ? (8'h01 << pack_index[2:0]) :
                    !b_we ? 8'h00 : wide_b ? 8'hff : word_pos[0] ? 8'hf0 : 8'h0f;
    wire [63:0] b_data = pack_b ? {8{pack_data}} : wide_b ? beat : {2{beat[31:0]}};
    logic [63:0] b_q, bypass_q;
    logic forward_q;
    always_ff @(posedge clk) begin
        for (int n = 0; n < 8; n++)
            if (be[n]) b_mem[b_addr_w][n*8+:8] <= b_data[n*8+:8];
        if (issue && !bypass) b_q <= b_mem[b_addr];
        if (issue) begin
            forward_q <= bypass;
            if (bypass) bypass_q <= wide_b ? beat : {beat[31:0], prev_word};
        end
    end
    assign b_word = forward_q ? bypass_q : b_q;
endmodule
