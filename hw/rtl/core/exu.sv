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
        E_IDLE, E_LSU, E_MDU, E_FPU, E_WB, E_DONE
    } exu_state_t;

    exu_state_t st;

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

    assign ex_ready = (st == E_IDLE);
    assign exu_busy = (st != E_IDLE);

    logic lsu_started;
    logic [LANES-1:0][31:0] rs3_q;
    logic [LANES-1:0] lane_todo;
    logic [LANES-1:0] issue_todo;

    // P0-1: FPU 是每 SM 一个的流水单元。这里一次性把该 warp 所有活跃 lane
    // 连续发进去(能被 fpu_ready 接多少就发多少), 每个 op 带 lane 号; 结果按
    // lane 回填到 wb_acc, 全部到齐才写回。不再"发一个 lane 等一个结果"。
    assign fpu_req  = (st == E_FPU) && issue_todo[lane_q];
    assign fpu_lane = lane_q;
    assign fpu_op   = dec_q.fpu_op;
    assign fpu_rm   = dec_q.frm;
    assign fpu_src1 = rs1_q[lane_q];
    assign fpu_src2 = rs2_q[lane_q];
    assign fpu_src3 = rs3_q[lane_q];
    assign mem_en = (st == E_LSU) && !lsu_started;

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
    assign mdu_en   = (st == E_MDU) && issue_todo[lane_q] && mdu_ready;
    assign mdu_ack  = (st == E_MDU) && mdu_done;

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

    //  写回数据选择
    logic [LANES-1:0][31:0] wb_now;

    always_comb begin : wb_pick
        integer li;
        wb_now = wb_acc;
        if (st == E_IDLE && ex_en) begin
            for (li = 0; li < LANES; li = li + 1) begin
                if (dec.setp_en)
                    wb_now[li] = dec.imm;
                else if (dec.is_tmov)
                    wb_now[li] = li[31:0];              // tid
                else if (dec.is_wmov)
                    wb_now[li] = {29'h0, warp_id};              // wid(3 位)
                else if (dec.alu_en)
                    wb_now[li] = alu_res[li];
            end
        end else if (st == E_LSU && mem_done) begin
            for (li = 0; li < LANES; li = li + 1)
                wb_now[li] = mem_done_rdata[li];
        end else if (st == E_DONE) begin
            wb_now = wb_acc;
        end
    end

    always_ff @(posedge clk) begin
        if (rst) begin
            st           <= E_IDLE;
            lane_q       <= '0;
            pc_q         <= '0;
            inst_q       <= '0;
            dec_q        <= '0;
            mask_q       <= '0;
            rs1_q        <= '0;
            rs2_q        <= '0;
            wb_acc       <= '0;
            wb_acc_done  <= '0;
            issued_mask  <= '0;
            wb_valid     <= 1'b0;
            wb_gpr_we    <= 1'b0;
            wb_gpr_addr  <= '0;
            wb_gpr_data  <= '0;
            wb_pred_we   <= 1'b0;
            wb_pred_addr <= '0;
            wb_pred_data <= '0;
            br_valid     <= 1'b0;
            exu_err      <= 1'b0;
            exu_err_code <= 4'd0;
            lsu_started  <= 1'b0;
            rs3_q        <= '0;
        end else begin
            wb_valid <= 1'b0;
            br_valid <= 1'b0;

            unique case (st)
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
                            exu_err_code <= 4'd1;       // ILLEGAL_INSTR
                            st           <= E_DONE;
                        end else if (dec.is_load || dec.is_store) begin
                            mem_we          <= dec.is_store;
                            mem_shared      <= dec.is_shared;
                            mem_pc          <= dec.pc;
                            mem_inst        <= dec.raw;
                            mem_rd          <= dec.rd;
                            mem_lane_addr   <= lane_addr_calc;
                            mem_lane_wdata  <= rs2_data;
                            st              <= E_LSU;
                        end else if (dec.fpu_en) begin
                            st <= E_FPU;
                        end else if (dec.mdu_en || dec.imad_en) begin
                            st <= E_MDU;
                        end else begin
                            // 单拍: ALU / setp / tmov / wmov / 分支 / nop
                            if (dec.is_branch) br_valid <= 1'b1;
                            wb_valid     <= 1'b1;
                            wb_gpr_we    <= dec.wr_gpr;
                            wb_gpr_addr  <= dec.rd;
                            wb_gpr_data  <= wb_now;
                            wb_pred_we   <= dec.setp_en;
                            // setp_pdst 是 p1/p2/p3 的 one-hot, 这里翻译成谓词号
                            wb_pred_addr <= dec.setp_pdst[2] ? `CLOG_PRED'(2'd3)
                                          : dec.setp_pdst[1] ? `CLOG_PRED'(2'd2)
                                                             : `CLOG_PRED'(2'd1);
                            wb_pred_data <= setp_bit;
                            st           <= E_DONE;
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
                        wb_valid     <= 1'b1;
                        wb_gpr_we    <= mem_done_rd;
                        wb_gpr_addr  <= mem_done_addr;
                        wb_gpr_data  <= mem_done_rdata;
                        st           <= E_DONE;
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
                    // 所有 lane 都已发射且结果都已回填 ⇒ 写回
                    if ((issue_todo == '0) && (lane_todo == '0)) st <= E_WB;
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
                        wb_acc[fpu_rsp_lane]      <= fpu_result;
                        wb_acc_done[fpu_rsp_lane] <= 1'b1;
                    end
                    if ((issue_todo == '0) && (lane_todo == '0)) st <= E_WB;
                end

                // MDU 与 FPU 连续发射完、结果到齐后共用同一个写回拍:
                // 目标寄存器与写使能都取自指令自身(dec_q), 不依赖单元的完成队列。
                E_WB: begin
                    wb_valid    <= 1'b1;
                    wb_gpr_we   <= dec_q.wr_gpr;
                    wb_gpr_addr <= dec_q.rd;
                    wb_gpr_data <= wb_acc;
                    st          <= E_DONE;
                end

                E_DONE: st <= E_IDLE;

                default: st <= E_IDLE;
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
