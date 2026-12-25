`include "defines.vh"

module exu import core_pkg::*; #(
    parameter int LANES = `WARP_SIZE
) (
    input  wire                     clk         ,
    input  wire                     rst         ,
    /* verilator lint_off UNUSEDSIGNAL */
    input  wire                     warp_active ,   // 本 warp 还没 exit(core 侧用停机控制)
    /* verilator lint_on UNUSEDSIGNAL */
    input  wire [2:0]               warp_id     ,  

    input  wire core_pkg::dec_info_t dec        ,
    input  wire [`WARP_SIZE-1:0]    eff_mask    ,
    input  wire [LANES-1:0][31:0]   rs1_data    ,
    input  wire [LANES-1:0][31:0]   rs2_data    ,
    input  wire [LANES-1:0][31:0]   rs3_data    ,  
    input  wire [LANES-1:0]         pred_data   ,   // 该指令所选谓词, 每 lane 1 bit
    input  wire                     ex_en       ,   // 本拍这条指令可以执行
    output logic                    ex_ready    ,   

    // ---- 写回(wbu) ----
    output logic                    wb_valid    ,
    output logic                    wb_gpr_we   ,
    output logic [`CLOG_GPR-1:0]    wb_gpr_addr ,
    output logic [LANES-1:0][31:0]  wb_gpr_data ,
    output logic                    wb_pred_we  ,
    output logic [`CLOG_PRED-1:0]   wb_pred_addr,
    output logic [LANES-1:0]        wb_pred_data,

    // ---- 分支(给 fetch 的 SIMT 栈) ----
    output logic                    br_valid    ,
    output logic [31:0]             br_target   ,
    output logic [LANES-1:0]        br_taken    ,

    // ---- 访存(同 warp 的 lsu) ----
    output logic                    mem_en      ,
    output logic                    mem_we      ,
    output logic                    mem_shared  ,
    output logic [31:0]             mem_pc      ,
    output logic [31:0]             mem_inst    ,
    output logic [4:0]              mem_rd      ,
    output logic [LANES-1:0][31:0]  mem_lane_addr,
    output logic [LANES-1:0][31:0]  mem_lane_wdata,
    input  wire                     mem_ready   ,
    input  wire                     mem_done    ,
    input  wire                     mem_done_rd ,
    input  wire [4:0]               mem_done_addr,
    input  wire [LANES-1:0][31:0]   mem_done_rdata,
    /* verilator lint_off UNUSEDSIGNAL */
    input  wire [LANES-1:0]         mem_done_we ,   // 每 lane 是否有写回, 由 mem_done_rd 统一表达
    /* verilator lint_on UNUSEDSIGNAL */
    input  wire                     mem_err     ,
    input  wire [3:0]               mem_err_code,

    // ---- FPU(每 SM 一个, 由 core 仲裁) ----
    // P0-1: warp 内 8 个 lane 连续发射, 不再逐 lane 等结果。每条 op 带 lane 号,
    // 结果由 core 按 tag 路由回来, 这里按 lane 累积到 wb_acc。
    output logic                    fpu_req     ,
    output logic [$clog2(LANES)-1:0] fpu_lane   ,
    output logic [6:0]              fpu_op      ,
    output logic [2:0]              fpu_rm      ,
    output logic [31:0]             fpu_src1    ,
    output logic [31:0]             fpu_src2    ,
    output logic [31:0]             fpu_src3    ,
    input  wire                     fpu_ready   ,
    input  wire                     fpu_rsp_valid,
    input  wire [$clog2(LANES)-1:0]  fpu_rsp_lane,
    input  wire [31:0]              fpu_result  ,

    // ---- 错误(本 warp 的第一处, core 汇总) ----
    output logic                    exu_err     ,
    output logic [3:0]              exu_err_code,
    output logic                    exu_busy
);

    localparam int LW = $clog2(LANES);

    logic [LANES-1:0][31:0] alu_src2;
    logic [LANES-1:0][31:0] alu_res;

    genvar gi;
    generate
        for (gi = 0; gi < LANES; gi = gi + 1) begin : g_alu
            assign alu_src2[gi] = dec.alu_src2_is_imm ? dec.imm : rs2_data[gi];
            alu u_alu (
                .alu_op  (dec.alu_op  ),
                .alu_src1(rs1_data[gi]),
                .alu_src2(alu_src2[gi]),
                .alu_result(alu_res[gi])
            );
        end
    endgenerate

    //  setp: 每 lane 一个比较位
    logic [LANES-1:0] setp_bit;

    function automatic logic cmp_setp(input logic [2:0] cond, input logic [1:0] fam,
                                      input logic [31:0] a, input logic [31:0] b);
        logic eq, lt, lt_u;   // lt_u: 无符号小于是有符号小的基础(符号不同时才不同)
        begin
            // 比较只在整数域上做(setp 的 FP 家族暂未接 FPU, 按位比较)
            eq   = (a == b);
            lt_u = (a < b);   // 仅计算一次无符号小于比较
            if (fam == 2'b1) lt = lt_u;
            else             lt = (a[31] ^ b[31]) ? a[31] : lt_u;
            unique case (cond)
                3'd0: cmp_setp = eq;
                3'd1: cmp_setp = ~eq;
                3'd2: cmp_setp = lt;
                3'd3: cmp_setp = ~lt;
                3'd4: cmp_setp = eq | lt;
                default: cmp_setp = ~(eq | lt);
            endcase
        end
    endfunction

    genvar gj;
    generate
        for (gj = 0; gj < LANES; gj = gj + 1) begin : g_setp
            assign setp_bit[gj] = cmp_setp(dec.setp_cond, dec.setp_family,
                                           rs1_data[gj], rs2_data[gj]);
        end
    endgenerate

    //  分支: 谓词为真的 lane
    assign br_taken = pred_data;
    assign br_target = dec.br_target;

    typedef enum logic [2:0] {
        E_IDLE, E_LSU, E_MDU, E_FPU, E_WB, E_ILL
    } exu_state_t;

    exu_state_t state;

    logic [LW-1:0]  lane_q;          // 当前要发射的 lane(FPU/MDU 共用)
    logic [31:0]    pc_q, inst_q;
    /* verilator lint_off UNUSEDSIGNAL */
    dec_info_t      dec_q;
    /* verilator lint_on UNUSEDSIGNAL */
    logic [LANES-1:0]       mask_q;
    logic [LANES-1:0][31:0] rs1_q, rs2_q;
    logic [LANES-1:0]       issued_mask;   // 已发射、结果还没回来
    logic [LANES-1:0]       wb_acc_done;
    logic [LANES-1:0][31:0] wb_acc;        // 多拍指令累积写回数据

    // LSU 在 mem_done 当拍组合写回：WBU 在同一个时钟沿采样，
    // 因此 E_LSU 直接回 E_IDLE，不再经过 E_DONE。
    logic                             wb_valid_q;
    logic                             wb_gpr_we_q;
    logic [`CLOG_GPR-1:0]             wb_gpr_addr_q;
    logic [LANES-1:0][31:0]           wb_gpr_data_q;
    logic                             wb_pred_we_q;
    logic [`CLOG_PRED-1:0]            wb_pred_addr_q;
    logic [LANES-1:0]                 wb_pred_data_q;
    wire                              lsu_wb = (state == E_LSU) && mem_done && !mem_err;
    // 单拍 ALU/branch/nop 也组合写回：E_IDLE 当拍 WBU 采样，
    // 随后直接回 W_IDLE，不再经过 E_DONE。core 需在 wb_valid 拍
    // 抑制 ex_en，避免同一条指令被再次接收。
    wire                              single_wb =
        (state == E_IDLE) && ex_en && (dec.ill_code == ILL_NONE) &&
        !dec.is_load && !dec.is_store && !dec.fpu_en &&
        !dec.mdu_en && !dec.imad_en;

    assign wb_valid     = wb_valid_q | lsu_wb | single_wb;
    assign wb_gpr_we    = single_wb ? dec.wr_gpr :
                          lsu_wb    ? mem_done_rd : wb_gpr_we_q;
    assign wb_gpr_addr  = single_wb ? dec.rd :
                          lsu_wb    ? mem_done_addr : wb_gpr_addr_q;
    assign wb_gpr_data  = single_wb ? wb_now :
                          lsu_wb    ? mem_done_rdata : wb_gpr_data_q;
    assign wb_pred_we   = single_wb ? dec.setp_en :
                          lsu_wb    ? 1'b0 : wb_pred_we_q;
    assign wb_pred_addr = single_wb
        ? (dec.setp_pdst[2] ? `CLOG_PRED'(2'd3)
         : dec.setp_pdst[1] ? `CLOG_PRED'(2'd2)
                            : `CLOG_PRED'(2'd1))
        : wb_pred_addr_q;
    assign wb_pred_data = single_wb ? setp_bit : wb_pred_data_q;

    assign ex_ready = (state == E_IDLE);
    assign exu_busy = (state != E_IDLE);

    logic lsu_started;
    logic [LANES-1:0][31:0] rs3_q;
    logic [LANES-1:0] lane_todo;
    logic [LANES-1:0] issue_todo;

    // P0-1: FPU 是每 SM 一个的流水单元。这里一次性把该 warp 所有活跃 lane
    // 连续发进去(能被 fpu_ready 接多少就发多少), 每个 op 带 lane 号; 结果按
    // lane 回填到 wb_acc, 全部到齐才写回。不再"发一个 lane 等一个结果"。
    // A reduction has a true dependency between lanes. Let the other
    // warps use this SM's FPU while waiting for the previous tagged result.
    wire reducing = dec_q.fmt == FMT_R && dec_q.funct3 == 3'b010 && dec_q.fpu_en;
    logic [31:0] fold_acc;
    assign fpu_req  = (state == E_FPU) && issue_todo[lane_q] &&
                      (!reducing || issued_mask == wb_acc_done);
    assign fpu_lane = lane_q;
    assign fpu_op   = dec_q.fpu_op;
    assign fpu_rm   = dec_q.frm;
    assign fpu_src1 = reducing ? fold_acc : rs1_q[lane_q];
    assign fpu_src2 = reducing ? rs1_q[lane_q] : rs2_q[lane_q];
    assign fpu_src3 = rs3_q[lane_q];
    assign mem_en = (state == E_LSU) && !lsu_started;

    assign lane_todo  = mask_q & ~wb_acc_done;
    assign issue_todo = mask_q & ~issued_mask;

    // ---------------- MDU: 连续发射 + tag 回填 ----------------
    logic        mdu_en, mdu_ack;
    logic        mdu_ready, mdu_done;
    logic [31:0] mdu_src1, mdu_src2, mdu_result;
    logic [LW-1:0] mdu_done_tag;
    /* verilator lint_off UNUSEDSIGNAL */
    // mdu 的完成现场
    logic [4:0]  mdu_rd_done;
    logic        mdu_gpr_we_done;
    logic [31:0] mdu_pc_done, mdu_inst_done;
    /* verilator lint_on UNUSEDSIGNAL */

    mdu #(.TAG_W(LW)) u_mdu (
        .clk            (clk            ),
        .rst            (rst            ),
        .mdu_en         (mdu_en         ),
        .mdu_op         (dec_q.mdu_op   ),
        .mdu_src1       (mdu_src1       ),
        .mdu_src2       (mdu_src2       ),
        .mdu_rd         (dec_q.rd       ),
        .mdu_gpr_we     (dec_q.wr_gpr   ),
        .mdu_pc         (pc_q           ),
        .mdu_inst       (inst_q         ),
        .mdu_tag        (lane_q         ),
        .mdu_ready      (mdu_ready      ),
        .mdu_done       (mdu_done       ),
        .mdu_result     (mdu_result     ),
        .mdu_done_rd    (mdu_rd_done    ),
        .mdu_done_gpr_we(mdu_gpr_we_done),
        .mdu_done_pc    (mdu_pc_done    ),
        .mdu_done_inst  (mdu_inst_done  ),
        .mdu_done_tag   (mdu_done_tag   ),
        .mdu_done_ack   (mdu_ack        )
    );

    assign mdu_src1 = rs1_q[lane_q];
    assign mdu_src2 = rs2_q[lane_q];
    // MDU 也是流水单元: 只要 ready, 就继续发下一个 lane; 结果带 tag 回来,
    // 按 tag 回填, 不依赖"当前 lane_q"(除法早结束会让完成顺序与发射顺序不同)。
    assign mdu_en   = (state == E_MDU) && issue_todo[lane_q] && mdu_ready;
    assign mdu_ack  = (state == E_MDU) && mdu_done;

    // 最低的待处理 lane
    function automatic logic [LW-1:0] first_lane(input logic [LANES-1:0] todo);
        logic found;
        int   k;
        begin
            found      = 1'b0;
            first_lane = '0;
            for (k = LANES - 1; k >= 0; k = k - 1) begin
                if (todo[k]) begin
                    first_lane = LW'(k);
                    found      = 1'b1;
                end
            end
            if (!found) first_lane = '0;
        end
    endfunction

    // Check high bits before narrowing the shuffle index. The extra bit
    // detects overflow in shfl.down. Masked or invalid sources select self.
    function automatic logic [LW-1:0] shuffle_src(
        input logic [LW-1:0] dst, input logic [31:0] arg,
        input logic [3:0] op, input logic [LANES-1:0] mask);
        logic [LW:0] src;
        begin
            case (op)
                4'd3: src = {1'b0, dst} + {1'b0, arg[LW-1:0]};
                4'd4: src = {1'b0, dst ^ arg[LW-1:0]};
                default: src = {1'b0, arg[LW-1:0]};
            endcase
            shuffle_src = (|arg[31:LW] || src[LW] || !mask[src[LW-1:0]])
                        ? dst : src[LW-1:0];
        end
    endfunction

    //  写回数据选择
    logic [LANES-1:0][31:0] wb_now;

    always_comb begin : wb_pick
        integer li;
        wb_now = wb_acc;
        if (state == E_IDLE && ex_en) begin
            for (li = 0; li < LANES; li = li + 1) begin
                if (dec.setp_en)
                    wb_now[li] = dec.imm;
                else if (dec.is_tmov)
                    wb_now[li] = li[31:0];              // tid
                else if (dec.is_wmov)
                    wb_now[li] = {29'h0, warp_id};              // wid(3 位)
                else if (dec.fmt == FMT_R && dec.funct3 == 3'b010)
                    wb_now[li] = rs1_data[shuffle_src(LW'(li), rs2_data[li], dec.funct4, eff_mask)];
                else if (dec.alu_en)
                    wb_now[li] = alu_res[li];
            end
        end else if (state == E_LSU && mem_done) begin
            for (li = 0; li < LANES; li = li + 1)
                wb_now[li] = mem_done_rdata[li];
        end else if (state == E_ILL) begin
            wb_now = wb_acc;
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            state           <= E_IDLE;
            lane_q       <= '0;
            pc_q         <= '0;
            inst_q       <= '0;
            dec_q        <= '0;
            mask_q       <= '0;
            fold_acc     <= '0;
            rs1_q        <= '0;
            rs2_q        <= '0;
            wb_acc       <= '0;
            wb_acc_done  <= '0;
            issued_mask  <= '0;
            wb_valid_q     <= 1'b0;
            wb_gpr_we_q    <= 1'b0;
            wb_gpr_addr_q  <= '0;
            wb_gpr_data_q  <= '0;
            wb_pred_we_q   <= 1'b0;
            wb_pred_addr_q <= '0;
            wb_pred_data_q <= '0;
            br_valid     <= 1'b0;
            exu_err      <= 1'b0;
            exu_err_code <= `SMERR_NONE;
            lsu_started  <= 1'b0;
            rs3_q        <= '0;
        end else begin
            wb_valid_q <= 1'b0;
            br_valid <= 1'b0;

            unique case (state)
                E_IDLE: begin
                    if (ex_en) begin
                        pc_q        <= dec.pc;
                        inst_q      <= dec.raw;
                        dec_q       <= dec;
                        mask_q      <= eff_mask;
                        rs1_q       <= rs1_data;
                        rs2_q       <= rs2_data;
                        rs3_q       <= rs3_data;
                        wb_acc      <= '0;
                        wb_acc_done <= '0;
                        issued_mask <= '0;
                        lane_q      <= first_lane(eff_mask);

                        if (dec.ill_code != ILL_NONE) begin
                            exu_err      <= 1'b1;
                            exu_err_code <= `SMERR_ILLEGAL_INSTR;       // ILLEGAL_INSTR
                            state           <= E_ILL;
                        end else if (dec.is_load || dec.is_store) begin
                            mem_we          <= dec.is_store;
                            mem_shared      <= dec.is_shared;
                            mem_pc          <= dec.pc;
                            mem_inst        <= dec.raw;
                            mem_rd          <= dec.rd;
                            mem_lane_addr   <= lane_addr_calc;
                            mem_lane_wdata  <= rs2_data;
                            state              <= E_LSU;
                        end else if (dec.fpu_en) begin
                            fold_acc <= rs2_data[first_lane(eff_mask)];
                            state <= E_FPU;
                        end else if (dec.mdu_en || dec.imad_en) begin
                            state <= E_MDU;
                        end else begin
                            // 单拍: ALU / setp / tmov / wmov / 分支 / nop
                            if (dec.is_branch) br_valid <= 1'b1;
                            // 写回由组合 wb_valid/wb_now 在当拍完成；
                            // 保持 E_IDLE，core 在 wb_valid 拍不再置 ex_en。
                            state           <= E_IDLE;
                        end
                    end
                end

                E_LSU: begin
                    if (!lsu_started && mem_ready) lsu_started <= 1'b1;
                    if (mem_done) begin
                        lsu_started  <= 1'b0;
                        if (mem_err) begin
                            exu_err      <= 1'b1;
                            exu_err_code <= mem_err_code;
                        end
                        // 写回由组合 wb_valid/数据在 mem_done 当拍完成，
                        // 这里直接回 IDLE，不占用 E_DONE。
                        state           <= E_IDLE;
                    end
                end

                E_MDU: begin
                    // 连续发射: 只要 mdu_ready 就发下一个 lane。MDU 内部是流水
                    // (乘法 2 级 / 除法 32 级迭代), 背靠背发射能把它的吞吐用满。
                    // 结果带 tag 回来, 除法早结束也不会错位。
                    if (mdu_en) begin
                        issued_mask[lane_q] <= 1'b1;
                        lane_q <= first_lane(issue_todo &
                                             ~({{(LANES-1){1'b0}}, 1'b1} << lane_q));
                    end
                    if (mdu_ack) begin
                        wb_acc[mdu_done_tag] <= dec_q.imad_en
                            ? (mdu_result + rs3_q[mdu_done_tag]) : mdu_result;
                        wb_acc_done[mdu_done_tag] <= 1'b1;
                    end
                    // 所有 lane 都已发射且结果都已回填 ⇒ 进入写回拍。
                    // wb_acc 在这一拍已经完整，直接锁存到 wb_gpr_data；
                    if ((issue_todo == '0) && (lane_todo == '0)) begin
                        wb_valid_q    <= 1'b1;
                        wb_gpr_we_q   <= dec_q.wr_gpr;
                        wb_gpr_addr_q <= dec_q.rd;
                        wb_gpr_data_q <= wb_acc;
                        state       <= E_WB;
                    end
                end

                E_FPU: begin
                    // 连续发射: 每个 lane 一个 op, 带 lane 号; FPU 流水能接多少
                    // 就发多少。结果按 fpu_rsp_lane 回填, 全部到齐才写回。
                    if (fpu_req && fpu_ready) begin
                        issued_mask[lane_q] <= 1'b1;
                        lane_q <= first_lane(issue_todo &
                                             ~({{(LANES-1){1'b0}}, 1'b1} << lane_q));
                    end
                    if (fpu_rsp_valid) begin
                        if (reducing) fold_acc <= fpu_result;
                        else wb_acc[fpu_rsp_lane] <= fpu_result;
                        wb_acc_done[fpu_rsp_lane] <= 1'b1;
                    end
                    if ((issue_todo == '0) && (lane_todo == '0)) begin
                        wb_valid_q    <= 1'b1;
                        wb_gpr_we_q   <= dec_q.wr_gpr;
                        wb_gpr_addr_q <= dec_q.rd;
                        wb_gpr_data_q <= reducing ? {LANES{fold_acc}} : wb_acc;
                        state       <= E_WB;
                    end
                end

                // MDU/FPU 的写回拍：wb_valid 已在前一拍置位，本拍 WBU 取数。
                E_WB: state <= E_IDLE;

                E_ILL: state <= E_IDLE;

                default: state <= E_IDLE;
            endcase
        end
    end

    // 访存地址 = rs1 + sext(imm9)
    logic [LANES-1:0][31:0] lane_addr_calc;
    genvar gk;
    generate
        for (gk = 0; gk < LANES; gk = gk + 1) begin : g_addr
            assign lane_addr_calc[gk] = rs1_data[gk] + dec.imm;
        end
    endgenerate

endmodule
