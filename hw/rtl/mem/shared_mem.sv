`include "defines.vh"

// ============================================================================
//  shared_mem —— SM 私有共享内存(ISA §3.2 / §8,  MEM_LSU.md §4.2)
//
//  每 SM 16KB, 8 bank, 单端口按 warp 服务:
//    · bank = addr[4:2],  bank 内字号 = addr[13:5];
//    · 所有 lane 同地址  = 同拍广播(1 轮);
//    · 同 bank 异地址    = 冲突, 每轮每 bank 只服务一个地址, 串行化;
//    · 额外拍数 conflict_extra = max_b(非空 bank 的不同地址数) − 1.
//
//  地址是**共享地址空间内的偏移**(0x0000..0x3FFF), 越界与未 4B 对齐分别报
//  err_oob / err_align(ISA §2.6 的架构错误, 由 LSU 翻成错误码)。
//
//  时序: 每轮 1 拍(每个 bank 同步读出后向同址 lane 广播);一次请求从 req_valid 到 rsp_valid 共
//  (轮数 + 1) 拍。
// ============================================================================

module shared_mem #(
    parameter int SIZE_BYTES = `SHARED_MEM_SIZE,
    parameter int LANES      = `WARP_SIZE,
    parameter int BANKS      = `SHARED_BANKS
) (
    input  wire                    clk            ,
    input  wire                    rst            ,
    // 请求 (valid 保持到 rsp_valid)
    input  wire                    req_valid      ,
    input  wire                    req_we         ,   // 1 = 写, 0 = 读
    input  wire [LANES-1:0]        lane_en        ,   // effective_mask
    input  wire [LANES-1:0][31:0]  lane_addr      ,
    input  wire [LANES-1:0][31:0]  lane_wdata     ,
    output wire                    req_ready      ,   // 空闲, 可接收请求
    // 响应
    output wire                    rsp_valid      ,   // 完成脉冲(1 拍)
    output wire [LANES-1:0][31:0]  lane_rdata     ,
    output wire [3:0]              conflict_extra ,   // 轮数 − 1
    // 错误(组合, 与请求同拍有效; 出错时整体不执行)
    output logic                   err_align      ,
    output logic                   err_oob
);

    localparam int WORDS      = SIZE_BYTES / 4;
    localparam int WORDS_BANK = WORDS / BANKS;
    localparam int IDX_W      = $clog2(WORDS_BANK);   // 9

    typedef enum logic [1:0] { S_IDLE, S_ROUND, S_DONE } state_t;
    state_t st, st_n;


    // ---- 请求锁存 ----
    logic                   we_q    ;
    logic [LANES-1:0]       pend_q  ;
    logic [LANES-1:0][31:0] addr_q  ;
    logic [LANES-1:0][31:0] wdata_q ;
    logic [3:0]             round_q ;

    // One address per bank per round. The lowest requesting lane picks
    // the row and supplies store data. Other lanes on that row broadcast.
    localparam int BANK_W = $clog2(BANKS);
    logic [LANES-1:0] serve, broadcast_q;
    logic [BANKS-1:0] selected;
    logic [IDX_W-1:0] row [BANKS];
    logic [31:0] store_data [BANKS], bank_data [BANKS];
    logic [LANES-1:0][31:0] rdata_r;

    for (genvar b = 0; b < BANKS; b++) begin : g_bank
        logic [31:0] mem [WORDS_BANK];
        logic [WORDS_BANK-1:0] initialized;
        logic [31:0] data_q;
        logic initialized_q;

        always_comb begin
            selected[b] = 1'b0;
            row[b] = '0;
            store_data[b] = '0;
            for (int l = LANES-1; l >= 0; l--) begin
                if (pend_q[l] && addr_q[l][2+:BANK_W] == BANK_W'(b)) begin
                    selected[b] = 1'b1;
                    row[b] = addr_q[l][2+BANK_W+:IDX_W];
                    store_data[b] = wdata_q[l];
                end
            end
        end

        // Reset only the validity bitmap, never the RAM data array.
        always_ff @(posedge clk) begin
            if (rst) initialized <= '0;
            else if (st == S_ROUND && selected[b]) begin
                if (we_q) begin
                    mem[row[b]] <= store_data[b];
                    initialized[row[b]] <= 1'b1;
                end else begin
                    data_q <= mem[row[b]];
                    initialized_q <= initialized[row[b]];
                end
            end
        end
        assign bank_data[b] = initialized_q ? data_q : 32'b0;
    end

    // Keep earlier rounds in rdata_r. The final synchronous RAM result
    // feeds S_DONE directly, without an extra empty S_ROUND cycle.
    for (genvar l = 0; l < LANES; l++) begin : g_response
        wire [BANK_W-1:0] bank = addr_q[l][2+:BANK_W];
        assign serve[l] = pend_q[l] && addr_q[l][2+BANK_W+:IDX_W] == row[bank];
        assign lane_rdata[l] = broadcast_q[l] ? bank_data[bank] : rdata_r[l];
    end

    // ---- 错误检查(组合, 与请求同拍; 只在 req_valid 有效时成立) ----
    integer ei;
    always_comb begin
        err_align = 1'b0;
        err_oob   = 1'b0;
        for (ei = 0; ei < LANES; ei = ei + 1) begin
            if (req_valid && lane_en[ei]) begin
                err_align |= (lane_addr[ei][1:0] != 2'b00);
                err_oob   |= (lane_addr[ei] >= 32'(SIZE_BYTES));
            end
        end
    end

    // ---- 状态机 ----
    always_ff @(posedge clk) begin
        if (rst) st <= S_IDLE;
        else     st <= st_n;
    end

    always_comb begin
        st_n = st;
        case (st)
            S_IDLE : if (req_valid && !err_align && !err_oob) st_n = S_ROUND;
            S_ROUND: st_n = (pend_q == serve) ? S_DONE : S_ROUND;
            S_DONE : st_n = S_IDLE;
            default: st_n = S_IDLE;
        endcase
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            we_q    <= 1'b0;
            pend_q  <= '0;
            addr_q  <= '0;
            wdata_q <= '0;
            round_q <= '0;
            rdata_r <= '0;
            broadcast_q <= '0;
        end else begin
            broadcast_q <= '0;
            case (st)
                S_IDLE: begin
                    if (req_valid && !err_align && !err_oob) begin
                        we_q    <= req_we;
                        pend_q  <= lane_en;
                        addr_q  <= lane_addr;
                        wdata_q <= lane_wdata;
                        round_q <= 4'd0;
                        rdata_r <= '0;
                    end
                end
                S_ROUND: begin
                    rdata_r     <= lane_rdata;
                    broadcast_q <= we_q ? '0 : serve;
                    pend_q      <= pend_q & ~serve;
                    round_q     <= round_q + 4'd1;
                end
                default: ;
            endcase
        end
    end

    assign req_ready      = (st == S_IDLE);
    assign rsp_valid      = (st == S_DONE);
    assign conflict_extra = (round_q == 4'd0) ? 4'd0 : (round_q - 4'd1);

endmodule
