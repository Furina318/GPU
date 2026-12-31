`include "defines.vh"

// ============================================================================
//  wcb —— 写合并缓冲(MEM_LSU.md §5 D1/D2,ISA §2.4/§2.5)
//
//  每个 SM 一份,8 项 × 32B 行。全局 store 先进这里按行合并,满足以下条件才写出去
//  (`out_*` 端口交给 `global_mem` 发 AXI 写):
//    · 下游空闲就交出去(本模块不做背压闸门);`empty`/`full` 供上层观察。
//
//  **读旁路(D2)**:`ld.g` 先查这里 ——
//    · 整行命中(请求的字都被写过)⇒ `rd_hit`,直接返回,不碰 AXI;
//    · 部分命中 ⇒ 走 AXI 读,回来时用 `mg_*` 端口把本缓冲里更新过的字叠上去
//      (store 之后立刻 load 必须看到新值)。
//
//  `wen` 是 32b 字掩码(ISA §3.2:全部字访问,没有字节写)。
// ============================================================================

module wcb #(
    parameter int ENTRIES = 8,
    parameter int WORDS   = 8          // 32B 行 = 8 个 32b 字
) (
    input  wire                    clk         ,
    input  wire                    rst         ,
    // ---- 写合并入口(store) ----
    input  wire                    wr_valid    ,
    input  wire [26:0]             wr_line     ,   // addr[31:5]
    input  wire [WORDS-1:0]        wr_wen      ,
    input  wire [WORDS-1:0][31:0]  wr_wdata    ,
    output logic                   wr_ready    ,   // 有空位,或命中已有项
    // ---- 读旁路(load) ----
    input  wire [26:0]             rd_line     ,
    input  wire [WORDS-1:0]        rd_wen      ,   // 想读的字(load 通常单字)
    output logic                   rd_hit      ,   // 整行命中:不必访问内存
    output logic [WORDS-1:0][31:0] rd_data     ,
    // ---- 读合并(AXI 回来的数据 + 本缓冲更新的字) ----
    input  wire [26:0]             mg_line     ,
    input  wire [WORDS-1:0][31:0]  mg_data_in  ,
    output logic [WORDS-1:0][31:0] mg_data_out ,
    output logic [WORDS-1:0]       mg_mask     ,   // 当前同行有效字，读请求握手时一起快照
    // ---- 缓冲状态 ----
    output logic                   empty       ,
    output logic                   full        ,   // 缓冲已满(需要腾位置)
    // ---- 写出口(每次一项,交给 global_mem) ----
    output logic                   out_valid   ,
    output logic [26:0]            out_line    ,
    output logic [WORDS-1:0]       out_wen     ,
    output logic [WORDS-1:0][31:0] out_wdata   ,
    input  wire                    out_ready
);

    localparam int IDX_W = (ENTRIES > 1) ? $clog2(ENTRIES) : 1;

    logic                    vld      [ENTRIES];
    logic [26:0]             line_mem [ENTRIES];
    logic [WORDS-1:0]        ok_mem   [ENTRIES];      // 本缓冲写过的字

    logic [IDX_W:0]          cnt;                     // 有效项数

    // ---- 写出口:选一个待冲刷项(最小编号优先) ----
    // 输出口 out_valid/out_line/out_wen/out_wdata 在端口表里声明, 这里只补索引。
    logic [IDX_W-1:0]        out_idx;

    // 本拍这一项正被写引擎取走。写引擎在同一个边沿就把它的数据拍进了自己的
    // 寄存器(wr_data_q/wr_wen_q), 之后再合并进来的字永远不会被写出去 ⇒
    // 这一项必须拒绝新的写合并, 让那次 store 去占一个空项。
    logic                    leave_now;
    assign leave_now = out_valid && out_ready;

    always_comb begin : pick_out
        integer oi;
        logic   found;                  // 局部变量: 不能拿 out_valid 自己当循环条件
        found     = 1'b0;
        out_idx   = '0;
        out_valid = 1'b0;
        out_line  = '0;
        out_wen   = '0;
        for (oi = 0; oi < ENTRIES; oi = oi + 1) begin
            if (vld[oi] && !found) begin
                found     = 1'b1;
                out_valid = 1'b1;
                out_idx   = IDX_W'(oi);
                out_line  = line_mem[oi];
                out_wen   = ok_mem[oi];
            end
        end
    end

    // ---- 组合查询:写命中项 / 空项 ----
    logic [IDX_W-1:0] hit_idx, free_idx;
    logic             hit_found, free_found;

    always_comb begin : find_slots
        integer qi;
        hit_idx    = '0;
        hit_found  = 1'b0;
        free_idx   = '0;
        free_found = 1'b0;
        for (qi = 0; qi < ENTRIES; qi = qi + 1) begin
            if (vld[qi] && (line_mem[qi] == wr_line) &&
                !(leave_now && (out_idx == IDX_W'(qi)))) begin
                hit_found = 1'b1;
                hit_idx   = IDX_W'(qi);
            end
            if (!vld[qi] && !free_found) begin
                free_found = 1'b1;
                free_idx   = IDX_W'(qi);
            end
        end
    end

    assign wr_ready = hit_found || free_found;

    // Select addresses before reading data so each word bank has one
    // write port and asynchronous reads. vld/ok_mem guard all stale data.
    logic [IDX_W-1:0] rd_idx, mg_idx;
    wire [IDX_W-1:0] wr_idx = hit_found ? hit_idx : free_idx;
    always_comb begin
        rd_idx = '0;
        rd_hit = 0;
        mg_idx = '0;
        mg_mask = '0;
        for (int i = 0; i < ENTRIES; i++) begin
            if (vld[i] && line_mem[i] == rd_line) begin
                rd_idx = IDX_W'(i);
                rd_hit = (rd_wen & ~ok_mem[i]) == '0;
            end
            if (vld[i] && line_mem[i] == mg_line) begin
                mg_idx = IDX_W'(i);
                mg_mask = ok_mem[i];
            end
        end
    end
    for (genvar w = 0; w < WORDS; w++) begin : bank
        (* ram_style = "distributed" *) logic [31:0] data [0:ENTRIES-1];
        always_ff @(posedge clk) begin
            if (wr_valid && wr_ready && (!hit_found || wr_wen[w]))
                data[wr_idx] <= wr_wdata[w];
        end
        assign out_wdata[w] = out_valid ? data[out_idx] : '0;
        assign rd_data[w] = rd_hit ? data[rd_idx] : '0;
        assign mg_data_out[w] = mg_mask[w] ? data[mg_idx] : mg_data_in[w];
    end

    // ---- 状态 ----
    logic do_alloc, do_remove;

    assign do_alloc  = wr_valid && wr_ready && !hit_found;
    assign do_remove = out_valid && out_ready;
    assign empty     = (cnt == '0);
    // Full depends only on registered occupancy. The optional sparse
    // drain policy uses it to decide out_ready in this same cycle.
    assign full      = cnt == (IDX_W+1)'(ENTRIES);

    always_ff @(posedge clk) begin
        if (rst) begin
            for (int i = 0; i < ENTRIES; i = i + 1) begin
                vld[i]      <= 1'b0;
                line_mem[i] <= '0;
                ok_mem[i]   <= '0;
            end
            cnt        <= '0;
        end else begin

            // 写合并(命中 ⇒ 就地更新;未命中 ⇒ 占一个空项)
            if (wr_valid && wr_ready) begin
                if (hit_found) begin
                    for (int wi = 0; wi < WORDS; wi = wi + 1) begin
                        if (wr_wen[wi]) begin
                            ok_mem[hit_idx][wi]  <= 1'b1;
                        end
                    end
                end else begin
                    vld[free_idx]      <= 1'b1;
                    line_mem[free_idx] <= wr_line;
                    for (int wi = 0; wi < WORDS; wi = wi + 1) begin
                        ok_mem[free_idx][wi]  <= wr_wen[wi];
                    end
                end
            end

            // 冲刷:每次交出一项
            if (do_remove)
                vld[out_idx] <= 1'b0;

            // 计数
            cnt <= cnt + (do_alloc ? {{IDX_W{1'b0}}, 1'b1} : '0) -
                         (do_remove ? {{IDX_W{1'b0}}, 1'b1} : '0);

        end
    end

endmodule
