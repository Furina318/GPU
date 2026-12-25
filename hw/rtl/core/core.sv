`include "defines.vh"

// ============================================================================
//  core —— 一个 SM(Streaming Multiprocessor)
//
//  每 SM:
//    · 4 个 warp, 每个 warp 私有 fetch / decode / exu / lsu 与 8 份 regfile;
//    · 共用 16KB 指令 SRAM、16KB 共享内存、一个 lsu_scheduler、一个取指口仲裁;
//    · 发射: 轮转, 每拍至多一个 warp 开始取指;
//    · bar.sync: SM 内屏障, 到齐后把 WCB 冲刷干净再一起放行;
//    · exit: warp 停用; 所有 warp 退出 ⇒ done。
// ============================================================================

module core import core_pkg::*; #(
    parameter int WARPS = `WARPS_PER_SM,
    parameter int LANES = `WARP_SIZE,
    parameter bit EXTRA_FADD = 1'b0,
    parameter int DIV_SLOTS = 2
) (
    input  wire                    clk            ,
    input  wire                    rst            ,

    // ---- CP: LAUNCH(单拍脉冲) ----
    input  wire                    err_clr        ,
    input  wire                    launch         ,
    input  wire [31:0]             launch_pc      ,
    input  wire [3:0]              launch_warps   ,   // 1..WARPS(本配置 1..4)
    input  wire [2:0]              warp_base      ,   // 本 SM 的 warp id 起始(SM0=0, SM1=WARPS)
    /* verilator lint_off UNUSEDSIGNAL */
    input  wire [3:0]              launch_flags   ,   // 只影响 CP 的准入检查, SM 侧不解释
    /* verilator lint_on UNUSEDSIGNAL */
    input  wire                    fetch_bank     ,   // 本 SM 当前从哪个 bank 取指

    // ---- CP: 指令预加载 ----
    input  wire                    sram_load_en   ,
    input  wire                    sram_load_bank ,   // 0/1: 写哪个 bank
    input  wire [12:0]             sram_load_addr ,
    input  wire [31:0]             sram_load_data ,
    input  wire                    sram_load_last ,
    output wire                    sram_load_done ,
    output wire                    sram_load_ovf  ,

    // ---- CP: 完成 / 错误 ----
    output logic                   sm_done        ,
    output logic [3:0]             sm_error       ,   // CMDS §8.2, 0 = 无错误
    output logic [31:0]            sm_fault_pc    ,

    // ---- 全局内存(经 lsu_scheduler → mem_subsystem) ----
    output logic                   gmem_rd_valid  ,
    input  wire                    gmem_rd_ready  ,
    output logic [26:0]            gmem_rd_line   ,
    output logic [LANES-1:0]       gmem_rd_wen    ,
    input  wire                    gmem_rsp_valid ,
    input  wire [26:0]             gmem_rsp_line  ,
    input  wire [LANES-1:0][31:0]  gmem_rsp_data  ,
    input  wire                    gmem_rsp_err   ,
    output logic                   gmem_wr_valid  ,
    input  wire                    gmem_wr_ready  ,
    output logic [26:0]            gmem_wr_line   ,
    output logic [LANES-1:0]       gmem_wr_wen    ,
    output logic [LANES-1:0][31:0] gmem_wr_wdata  ,
    input  wire                    gmem_wr_err    ,
    output logic                   flush_req      ,
    input  wire                    flush_done     ,
    output logic                   mem_busy
);

    // warp 索引的位宽(4 warp ⇒ 2 位)。整套逻辑都按 `WARPS` 参数化, 想改成
    // 每 SM 8 个 warp 只需要调 `WARPS_PER_SM`, 这些索引跟着自动变宽。
    localparam int WARPS_W = (WARPS > 1) ? $clog2(WARPS) : 1;

    // ======================================================================
    //  共享资源: 指令 SRAM / 共享内存 / 调度器
    // ======================================================================
    logic                     imem_fetch_en;
    logic [`CLOG_INSTR-1:0]   imem_fetch_addr;
    logic [31:0]              imem_fetch_data;

    instr_mem u_imem (
        .clk        (clk),
        .rst        (rst),
        .load_en    (sram_load_en),
        .load_bank  (sram_load_bank),
        .load_addr  (sram_load_addr[`CLOG_INSTR:0]),
        .load_data  (sram_load_data),
        .load_last  (sram_load_last),
        .load_done  (sram_load_done),
        .err_ovf    (sram_load_ovf),
        .fetch_en   (imem_fetch_en),
        .fetch_bank (fetch_bank),
        .fetch_addr (imem_fetch_addr),
        .fetch_data (imem_fetch_data)
    );

    logic                   smem_req_valid, smem_req_we;
    logic [LANES-1:0]       smem_lane_en;
    logic [LANES-1:0][31:0] smem_lane_addr, smem_lane_wdata;
    logic                   smem_req_ready, smem_rsp_valid;
    logic [LANES-1:0][31:0] smem_rsp_data;
    logic [3:0]             smem_conflict;
    logic                   smem_err_align, smem_err_oob;

    shared_mem #(.SIZE_BYTES(`SHARED_MEM_SIZE), .LANES(LANES), .BANKS(`SHARED_BANKS)) u_smem (
        .clk            (clk),
        .rst            (rst),
        .req_valid      (smem_req_valid),
        .req_we         (smem_req_we),
        .lane_en        (smem_lane_en),
        .lane_addr      (smem_lane_addr),
        .lane_wdata     (smem_lane_wdata),
        .req_ready      (smem_req_ready),
        .rsp_valid      (smem_rsp_valid),
        .lane_rdata     (smem_rsp_data),
        .conflict_extra (smem_conflict),
        .err_align      (smem_err_align),
        .err_oob        (smem_err_oob)
    );

    // ---- 每 warp 的调度器端口 ----
    logic [WARPS-1:0]                   w_smem_req_valid, w_smem_req_we;
    logic [WARPS-1:0][LANES-1:0]        w_smem_lane_en;
    logic [WARPS-1:0][LANES-1:0][31:0]  w_smem_lane_addr, w_smem_lane_wdata;
    logic [WARPS-1:0]                   w_smem_req_ready, w_smem_rsp_valid;
    logic [WARPS-1:0][LANES-1:0][31:0]  w_smem_rsp_data;
    logic [WARPS-1:0][3:0]              w_smem_conflict;
    logic [WARPS-1:0]                   w_gmem_req_valid, w_gmem_req_we;
    logic [WARPS-1:0][26:0]             w_gmem_req_line;
    logic [WARPS-1:0][LANES-1:0]        w_gmem_req_wen;
    logic [WARPS-1:0][LANES-1:0][31:0]  w_gmem_req_wdata;
    logic [WARPS-1:0]                   w_gmem_req_ready, w_gmem_rsp_valid;
    logic [WARPS-1:0][LANES-1:0][31:0]  w_gmem_rsp_data;
    logic [WARPS-1:0]                   w_gmem_rsp_err;
    logic [WARPS-1:0]                   w_flush_req, w_flush_done;

    lsu_scheduler #(.WARPS(WARPS), .LANES(LANES)) u_sched (
        .clk              (clk),
        .rst              (rst),
        .w_smem_req_valid (w_smem_req_valid),
        .w_smem_req_we    (w_smem_req_we),
        .w_smem_lane_en   (w_smem_lane_en),
        .w_smem_lane_addr (w_smem_lane_addr),
        .w_smem_lane_wdata(w_smem_lane_wdata),
        .w_smem_req_ready (w_smem_req_ready),
        .w_smem_rsp_valid (w_smem_rsp_valid),
        .w_smem_rsp_data  (w_smem_rsp_data),
        .w_smem_conflict  (w_smem_conflict),
        .w_gmem_req_valid (w_gmem_req_valid),
        .w_gmem_req_we    (w_gmem_req_we),
        .w_gmem_req_line  (w_gmem_req_line),
        .w_gmem_req_wen   (w_gmem_req_wen),
        .w_gmem_req_wdata (w_gmem_req_wdata),
        .w_gmem_req_ready (w_gmem_req_ready),
        .w_gmem_rsp_valid (w_gmem_rsp_valid),
        .w_gmem_rsp_data  (w_gmem_rsp_data),
        .w_gmem_rsp_err   (w_gmem_rsp_err),
        .w_flush_req      (w_flush_req),
        .w_flush_done     (w_flush_done),
        .smem_req_valid   (smem_req_valid),
        .smem_req_we      (smem_req_we),
        .smem_lane_en     (smem_lane_en),
        .smem_lane_addr   (smem_lane_addr),
        .smem_lane_wdata  (smem_lane_wdata),
        .smem_req_ready   (smem_req_ready),
        .smem_rsp_valid   (smem_rsp_valid),
        .smem_rsp_data    (smem_rsp_data),
        .smem_conflict    (smem_conflict),
        .smem_err_align   (smem_err_align),
        .smem_err_oob     (smem_err_oob),
        .gmem_rd_valid    (gmem_rd_valid),
        .gmem_rd_ready    (gmem_rd_ready),
        .gmem_rd_line     (gmem_rd_line),
        .gmem_rd_wen      (gmem_rd_wen),
        .gmem_rsp_valid   (gmem_rsp_valid),
        .gmem_rsp_line    (gmem_rsp_line),
        .gmem_rsp_data    (gmem_rsp_data),
        .gmem_rsp_err     (gmem_rsp_err),
        .gmem_wr_valid    (gmem_wr_valid),
        .gmem_wr_ready    (gmem_wr_ready),
        .gmem_wr_line     (gmem_wr_line),
        .gmem_wr_wen      (gmem_wr_wen),
        .gmem_wr_wdata    (gmem_wr_wdata),
        .gmem_wr_err      (gmem_wr_err),
        .flush_req        (flush_req),
        .flush_done       (flush_done),
        .busy             (mem_busy)
    );

    // ======================================================================
    //  全局状态
    // ======================================================================
    logic [WARPS-1:0] warp_run;
    logic [WARPS-1:0] warp_exit;
    logic [WARPS-1:0] warp_bar;
    logic [WARPS-1:0] warp_done;        // 每 warp 已退休(等下一次 launch)
    logic [WARPS-1:0] warp_retire;      // 每 warp 的"可以退休"脉冲
    logic             flush_commit;
    logic [WARPS-1:0] warp_err_pulse;
    logic [3:0]       warp_err_code [WARPS];
    logic [31:0]      warp_err_pc  [WARPS];
    logic             sm_halt;

    // ---- FPU(每 SM 一个, 4 个 warp 共享) ----
    // P0-1: 一个 warp 可以把 8 个 lane 连续发进 FPU, 所以 fpu_id 不再只是 warp
    // 号, 而是 {warp, lane} 的 tag; 结果按 tag 路由回对应 warp 的对应 lane。
    localparam int FPU_LANE_W = $clog2(LANES);
    localparam int FPU_TAG_W  = WARPS_W + FPU_LANE_W;
    logic [WARPS-1:0]        f_req;
    logic [WARPS-1:0][FPU_LANE_W-1:0] f_lane;
    logic [WARPS-1:0][6:0]   f_op;
    logic [WARPS-1:0][2:0]   f_rm;
    logic [WARPS-1:0][31:0]  f_src1, f_src2, f_src3;
    logic [WARPS-1:0]        f_ready, f_rsp;
    logic [WARPS-1:0][FPU_LANE_W-1:0] f_rsp_lane;
    logic [WARPS-1:0][FPU_TAG_W-1:0] f_tag;
    logic [31:0]             f_result;
    logic                    fpu_any, fpu_rdy, fpu_out;
    logic [WARPS_W-1:0]      fpu_sel, fpu_ptr;
    logic [FPU_TAG_W-1:0]    fpu_id_o;
    logic [WARPS-1:0]        main_req, add_req;
    logic [WARPS_W-1:0]      add_sel;
    logic                    add_out;
    logic [FPU_TAG_W-1:0]    add_id_o;
    logic [31:0]             add_result;

    // 共享端口的轮转仲裁: 从 ptr 之后开始, 找第一个请求者。
    // 取指口与 FPU 口共用这一段 —— 两处原本各写一份循环, 只差一个起始偏移。
    function automatic logic [WARPS_W-1:0] rr_pick(input logic [WARPS-1:0] req,
                                                   input logic [WARPS_W-1:0] ptr);
        integer k;
        logic [WARPS_W-1:0] idx;
        rr_pick = '0;
        for (k = WARPS - 1; k >= 0; k = k - 1) begin
            idx = WARPS_W'((int'(ptr) + 1 + k) % WARPS);
            if (req[idx]) rr_pick = idx;   // 越靠近 ptr+1 的越晚写, 最终胜出
        end
    endfunction

    // Each warp waits for all lanes of one FP instruction before issuing
    // another. Pinning the whole instruction to one port means the two
    // writebacks can never target the same warp, even with variable latencies.
    assign main_req = f_req & ~add_req;
    assign fpu_any = |main_req;
    logic fpu_locked;
    logic [WARPS_W-1:0] fpu_hold;
    assign fpu_sel = fpu_locked ? fpu_hold : rr_pick(main_req, fpu_ptr);

    always_ff @(posedge clk) begin
        if (rst) begin
            fpu_locked <= 1'b0;
            fpu_ptr    <= WARPS_W'(WARPS-1);
            fpu_hold   <= '0;
        end else begin
            fpu_locked <= fpu_any && !fpu_rdy;
            if (fpu_any && !fpu_rdy) fpu_hold <= fpu_sel;
            if (fpu_any && fpu_rdy) fpu_ptr <= fpu_sel;
        end
    end

    fpu_pkg::fpu_req_t fpu_req_packed;
    fpu_pkg::fpu_rsp_t fpu_rsp_packed;

    always_comb begin
        fpu_req_packed.op   = f_op[fpu_sel];
        fpu_req_packed.rm   = f_rm[fpu_sel];
        fpu_req_packed.src1 = f_src1[fpu_sel];
        fpu_req_packed.src2 = f_src2[fpu_sel];
        fpu_req_packed.src3 = f_src3[fpu_sel];
    end

    fpu #(.ID_WIDTH(FPU_TAG_W), .DIV_SLOTS(DIV_SLOTS)) u_fpu (
        .clk       (clk           ),
        .rst       (rst           ),
        .valid     (fpu_any       ),
        .ready     (fpu_rdy       ),
        .req       (fpu_req_packed),
        .flush     (1'b0          ),
        .flush_id  (FPU_TAG_W'(0) ),
        .fpu_id    (f_tag[fpu_sel]),
        .fpu_valid (fpu_out       ),
        .fpu_id_o  (fpu_id_o      ),
        .fpu_rsp   (fpu_rsp_packed)
    );

    // Optional independent FADD/FSUB port. Reuse the exact FMA rounding and
    // special cases with fixed op (1 * a + (+/-b)). No writeback arbitration.
    if (EXTRA_FADD) begin : g_fadd
        logic [WARPS_W-1:0] ptr;
        wire [31:0] a = f_src1[add_sel];
        wire [31:0] b = f_src2[add_sel];
        wire subtract = f_op[add_sel] == FPU_FSUB;
        wire sign_a, zero_a, inf_a, nan_a, snan_a;
        wire sign_b, zero_b, inf_b, nan_b, snan_b;
        wire [8:0] exp_a, exp_b;
        wire [23:0] sig_a, sig_b;

        assign add_sel = rr_pick(add_req, ptr);
        always_ff @(posedge clk) begin
            if (rst) ptr <= WARPS_W'(WARPS-1);
            else if (|add_req) ptr <= add_sel;
        end

        /* verilator lint_off PINCONNECTEMPTY */
        fpu_decoder u_a (
            .a(a), .sign(sign_a), .exp(exp_a), .sig(sig_a), .is_zero(zero_a),
            .is_inf(inf_a), .is_nan(nan_a), .is_snan(snan_a),
            .is_subnormal(), .is_normal(), .is_qnan()
        );
        fpu_decoder u_b (
            .a(b), .sign(sign_b), .exp(exp_b), .sig(sig_b), .is_zero(zero_b),
            .is_inf(inf_b), .is_nan(nan_b), .is_snan(snan_b),
            .is_subnormal(), .is_normal(), .is_qnan()
        );
        fma_unit #(.ID_WIDTH(FPU_TAG_W)) u_add (
            .clk(clk), .rst(rst), .issue_valid(|add_req), .issue_id(f_tag[add_sel]),
            .op(FPU_FADD), .rm(f_rm[add_sel]),
            .s1_sign(sign_a), .s1_exp(exp_a), .s1_sig(sig_a), .s1_zero(zero_a),
            .s1_inf(inf_a), .s1_nan(nan_a), .s1_snan(snan_a),
            .s2_sign(sign_b ^ subtract), .s2_exp(exp_b), .s2_sig(sig_b), .s2_zero(zero_b),
            .s2_inf(inf_b), .s2_nan(nan_b), .s2_snan(snan_b),
            .s3_sign(1'b0), .s3_exp('0), .s3_sig('0), .s3_zero(1'b1),
            .s3_inf(1'b0), .s3_nan(1'b0), .s3_snan(1'b0),
            .flush(1'b0), .flush_id('0), .wb_ack(1'b1), .busy_o(),
            .wb_valid(add_out), .wb_id(add_id_o), .wb_result(add_result), .wb_fflags()
        );
        /* verilator lint_on PINCONNECTEMPTY */
    end else begin : g_no_fadd
        assign add_sel = '0;
        assign add_out = 1'b0;
        assign add_id_o = '0;
        assign add_result = '0;
    end

    assign f_result = fpu_rsp_packed.result;
    /* verilator lint_off UNUSEDSIGNAL */
    wire [4:0] fpu_fflags_keep = fpu_rsp_packed.fflags;   // §: FP 异常全非 trapping, 标志位不参与控制
    /* verilator lint_on UNUSEDSIGNAL */

    // ---- 取指口仲裁(N 抢 1, 同地址合并) ----
    logic [WARPS_W-1:0] imem_owner;      // 本拍被选中的 warp(轮转结果)
    logic [WARPS_W-1:0] imem_owner_q;    // 上一拍被选中的 warp(只当轮转指针)
    logic [WARPS-1:0]   imem_share;      // 本拍: 与 owner 读同一字地址的请求者(含 owner)
    logic [WARPS-1:0]   imem_share_q;    // 上一拍的 imem_share = 本拍的回读者
    logic [WARPS-1:0] f_imem_req_valid;
    logic [WARPS-1:0][31:0] f_imem_req_pc;

    // 轮转: 从上一个被服务者之后开始找 —— 否则 0 号 warp 会一直以
    // "最小号"赢得仲裁, 其余 warp 永久饥饿(多 warp 用例死锁的根因)。
    // 一拍一发: 指令 SRAM 是单读口 + 固定 1 拍回读, 这一拍发出的地址与这一拍
    // 回来的数据属于不同的请求(见下面的 imem_share_q), 互不干扰 —— 所以不需要
    // "上一次还没回读就停发"的闸门, 原来那个闸门把发射率砍成了 1/2。
    assign imem_fetch_en   = |f_imem_req_valid;
    assign imem_owner      = rr_pick(f_imem_req_valid, imem_owner_q);
    assign imem_fetch_addr = f_imem_req_pc[imem_owner][`CLOG_INSTR+1:2];

    // 同地址合并: 与 owner 读同一个 SRAM 字的 warp 一起被授予, 共用这一拍的回读。
    // 内核入口、bar.sync 放行之后、以及锁步循环里, 多个 warp 的 PC 本来就相同,
    // 一次读就能喂饱全部 —— 不必让它们排队各读一次。
    always_comb begin
        imem_share = '0;
        for (int s = 0; s < WARPS; s = s + 1)
            imem_share[s] = f_imem_req_valid[s] &&
                (f_imem_req_pc[s][`CLOG_INSTR+1:2] ==
                 f_imem_req_pc[imem_owner][`CLOG_INSTR+1:2]);
    end

    // 回读者的记账: SRAM 固定 1 拍回读 ⇒ 本拍的回读属于上一拍的授予集合。
    // 只需要一个寄存器(上一拍的授予集合), 不需要额外的 busy 状态位。
    always_ff @(posedge clk) begin
        if (rst) begin
            imem_owner_q <= '0;
            imem_share_q <= '0;
        end else begin
            imem_share_q <= imem_fetch_en ? imem_share : '0;
            if (imem_fetch_en) imem_owner_q <= imem_owner;
        end
    end

    // ======================================================================
    //  每 warp 的数据通路
    // ======================================================================
    genvar wi;
    generate
        for (wi = 0; wi < WARPS; wi = wi + 1) begin : g_warp
            localparam int W = wi;

            /* verilator lint_off UNUSEDSIGNAL */
            logic                   fet_in_valid, fet_in_ready;   // ready 只作观察
            /* verilator lint_on UNUSEDSIGNAL */
            logic                   fet_out_valid;
            // 握手用组合的 ready: warp 停在 W_IDLE 就代表前端随时能接一条指令。
            // 原来它是寄存器(离开 W_IDLE 时清 0、回到 W_IDLE 后下一拍才置 1),
            // 于是每取一条指令都白等一拍 —— 组合化之后取指到译码少一拍。
            logic                   fet_out_ready;
            // 缩减 launch_warps 后，未重启的 warp 可能仍握有上次 exit 之后的预取。
            assign fet_out_ready = warp_run[W] && (wst == W_IDLE) && !dec_in_v;
            logic [31:0]            f_pc, f_inst;
            logic [LANES-1:0]       f_inst_mask;
            logic [31:0]            f_target_pc;
            logic                   f_target_valid;
            logic [LANES-1:0]       f_target_taken;
            /* verilator lint_off UNUSEDSIGNAL */
            logic                   f_br_pending, f_br_local, f_br_resolved;
            logic [LANES-1:0]       f_active_mask;
            logic                   f_stack_empty;
            logic [3:0]             f_stack_depth;
            logic                   f_halted;
            /* verilator lint_on UNUSEDSIGNAL */
            logic [31:0]            f_fault_pc;
            logic                   f_err_imem, f_err_no_recov, f_err_simt_ovf, f_err_internal;

            logic [31:0]            latch_pc, latch_inst;
            logic                   dec_in_v;
            /* verilator lint_off UNUSEDSIGNAL */
            core_pkg::handshake     dec_out;    // 只取 .valid(ready 恒 1, decode 每拍都能收)
            /* verilator lint_on UNUSEDSIGNAL */
            dec_info_t              dec_info, dec_lat;
            /* verilator lint_off UNUSEDSIGNAL */
            logic                   dec_lat_vld;
            /* verilator lint_on UNUSEDSIGNAL */
            logic [LANES-1:0]       mask_lat;
            logic                   stack_empty_lat;

            logic                   ex_en, ex_ready;
            logic [LANES-1:0][31:0] rs1_d, rs2_d, rs3_d;
            logic [LANES-1:0]       pred_d, pred_raw;
            logic                   wb_valid, wb_gpr_we, wb_pred_we;
            logic [`CLOG_GPR-1:0]   wb_gpr_addr;
            logic [`CLOG_PRED-1:0]  wb_pred_addr;
            logic [LANES-1:0][31:0] wb_gpr_data;
            logic [LANES-1:0]       wb_pred_data;
            // 写回单元: 把"指令谓词 × SIMT 活跃掩码"落到每 lane 的写使能上。
            // 谓词为假的 lane 不能改寄存器 —— 未加谓词的指令用 p0(恒真, ISA §4.2)。
            logic [LANES-1:0]                 wb_eff_mask;
            logic [LANES-1:0]                 wb_gpr_en_l, wb_pred_en_l;
            logic [LANES-1:0][`CLOG_GPR-1:0]  wb_gpr_addr_l;
            logic [LANES-1:0][31:0]           wb_gpr_data_l;
            logic [LANES-1:0][`CLOG_PRED-1:0] wb_pred_addr_l;
            logic [LANES-1:0]                 wb_pred_data_l;
            logic [31:0]                      wb_gpr_data_u [0:LANES-1];
            logic                   x_br_valid;
            logic [31:0]            x_br_target;
            logic [LANES-1:0]       x_br_taken;
            logic                   x_mem_en, x_mem_we, x_mem_shared;
            logic [31:0]            x_mem_pc, x_mem_inst;
            logic [4:0]             x_mem_rd;
            logic [LANES-1:0][31:0] x_mem_addr, x_mem_wdata;
            logic                   x_mem_ready, x_mem_done, x_mem_done_rd, x_mem_err;
            logic [4:0]             x_mem_done_addr;
            logic [LANES-1:0][31:0] x_mem_done_rdata;
            logic [LANES-1:0]       x_mem_done_we;
            logic [3:0]             x_mem_err_code;
            logic                   x_exu_err;
            logic [3:0]             x_exu_err_code;
            /* verilator lint_off UNUSEDSIGNAL */
            logic                   x_exu_busy;
            /* verilator lint_on UNUSEDSIGNAL */
            logic                   br_pend_q;

            logic [2:0] wst;
            localparam logic [2:0]
                W_IDLE = 3'd0,
                W_EXEC = 3'd3, W_BAR = 3'd4, W_EXIT = 3'd5,
                W_RETIRED = 3'd6;              // 已退休(等下一次 launch)

            // ---------------- fetch ----------------
            fetch u_fetch (
                .clk            (clk),
                .rst            (rst),
                .halt           (sm_halt),
                .launch         (launch && (W[3:0] < launch_warps)),
                .launch_pc      (launch_pc),
                .launch_warp    ({LANES{1'b1}}),
                .fet_in_valid   (fet_in_valid),
                .fet_in_ready   (fet_in_ready),
                .fet_out_valid  (fet_out_valid),
                .fet_out_ready  (fet_out_ready),
                .pc             (f_pc),
                .inst           (f_inst),
                .inst_mask      (f_inst_mask),
                .target_pc      (f_target_pc),
                .target_valid   (f_target_valid),
                .target_taken   (f_target_taken),
                .imem_req_valid (f_imem_req_valid[W]),
                .imem_req_pc    (f_imem_req_pc[W]),
                .imem_req_ready (imem_fetch_en && imem_share[W]),
                .imem_rsp_valid (imem_share_q[W]),
                .imem_rsp_inst  (imem_fetch_data),
                .br_pending     (f_br_pending),
                .br_local       (f_br_local),
                .br_resolved    (f_br_resolved),
                .active_mask    (f_active_mask),
                .stack_empty    (f_stack_empty),
                .stack_depth    (f_stack_depth),
                .fault_pc       (f_fault_pc),
                .err_imem       (f_err_imem),
                .err_no_recov   (f_err_no_recov),
                .err_simt_ovf   (f_err_simt_ovf),
                .err_internal   (f_err_internal),
                .halted         (f_halted)
            );

            always_ff @(posedge clk) begin
                // @p0 / @!p0 已由 fetch 处理，不能把 EXU 的重复回复留给下一条分支。
                if (rst || launch || sm_halt || f_br_resolved || f_err_no_recov || f_err_imem)
                    br_pend_q <= 1'b0;
                else if (x_br_valid && f_br_pending)
                    br_pend_q <= 1'b1;
            end
            assign f_target_valid = br_pend_q;
            assign f_target_pc    = x_br_target;
            assign f_target_taken = x_br_taken;

            // ---------------- decode ----------------
            core_pkg::handshake dec_in_w;
            assign dec_in_w = '{valid: dec_in_v, ready: 1'b1};
            decode u_decode (
                .clk     (clk),
                .rst     (rst),
                .dec_in  (dec_in_w),
                .dec_out (dec_out),
                .in_pc   (latch_pc),
                .in_inst (latch_inst),
                .dec_info(dec_info)
            );

            // ---------------- 写回单元(每 warp 一份) ----------------
            assign pred_d      = pred_raw ^ {LANES{dec_lat.pred_inv}};
            assign wb_eff_mask = dec_lat.pred_used ? (mask_lat & pred_d) : mask_lat;

            genvar gi;
            for (gi = 0; gi < LANES; gi = gi + 1) begin : g_wb_in
                assign wb_gpr_data_u[gi] = wb_gpr_data[gi];
            end

            // wbu 是纯组合的写回成形单元(把"指令谓词 + lane 掩码"落到每 lane 的写使能)
            wbu u_wbu (
                .valid           (wb_valid),
                .effective_mask  (wb_eff_mask),
                .gpr_wr_en_in    (wb_gpr_we),
                .gpr_wr_addr_in  (wb_gpr_addr),
                .gpr_wr_data_in  (wb_gpr_data_u),
                .pred_wr_en_in   (wb_pred_we),
                .pred_wr_addr_in (wb_pred_addr),
                .pred_wr_data_in (wb_pred_data),
                .gpr_wr_en       (wb_gpr_en_l),
                .gpr_wr_addr     (wb_gpr_addr_l),
                .gpr_wr_data     (wb_gpr_data_l),
                .pred_wr_en      (wb_pred_en_l),
                .pred_wr_addr    (wb_pred_addr_l),
                .pred_wr_data    (wb_pred_data_l)
            );

            // ---------------- 8 份 regfile ----------------
            genvar li;
            for (li = 0; li < LANES; li = li + 1) begin : g_lane
                regfile u_rf (
                    .clk          (clk),
                    .valid        (1'b1),
                    .clear        (rst || launch),
                    .gpr_wr_addr  (wb_gpr_addr_l[li]),
                    .gpr_wr_en    (wb_gpr_en_l[li]),
                    .gpr_wr_data  (wb_gpr_data_l[li]),
                    .gpr_rs1_addr (dec_lat.rs1),
                    .gpr_rs2_addr (dec_lat.rs2),
                    .gpr_rs3_addr (dec_lat.rs3),
                    .gpr_rs1_data (rs1_d[li]),
                    .gpr_rs2_data (rs2_d[li]),
                    .gpr_rs3_data (rs3_d[li]),
                    .pred_wr_addr (wb_pred_addr_l[li]),
                    .pred_wr_en   (wb_pred_en_l[li]),
                    .pred_wr_data (wb_pred_data_l[li]),
                    .pred_rd_addr (dec_lat.pred_psel),
                    .pred_rd_data (pred_raw[li])
                );
            end

            // FPU 的发起许可与结果路由(每个 warp 一份)
            assign add_req[W] = EXTRA_FADD && (W % 2 == 1) && f_req[W] &&
                                (f_op[W] == FPU_FADD || f_op[W] == FPU_FSUB);
            wire add_return = add_out && (add_id_o[FPU_LANE_W +: WARPS_W] == WARPS_W'(W));
            wire main_return = fpu_out && (fpu_id_o[FPU_LANE_W +: WARPS_W] == WARPS_W'(W));
            assign f_ready[W] = (add_req[W] && add_sel == WARPS_W'(W)) ||
                                (fpu_any && fpu_rdy && fpu_sel == WARPS_W'(W));
            assign f_rsp[W] = add_return || main_return;
            assign f_rsp_lane[W] = add_return ? add_id_o[FPU_LANE_W-1:0] : fpu_id_o[FPU_LANE_W-1:0];
            assign f_tag[W]      = {WARPS_W'(W), f_lane[W]};

            // ---------------- exu ----------------
            exu #(.LANES(LANES)) u_exu (
                .clk            (clk),
                .rst            (rst),
                .warp_active    (warp_run[W]),
                .warp_id        (3'(W) + warp_base),
                .dec            (dec_lat),
                // FPU/MDU issue and completion must visit exactly the lanes
                // eligible for writeback. An empty predicate issues no tags.
                .eff_mask       (wb_eff_mask),
                .rs1_data       (rs1_d),
                .rs2_data       (rs2_d),
                .rs3_data       (rs3_d),
                .pred_data      (pred_d),
                .ex_en          (ex_en),
                .ex_ready       (ex_ready),
                .wb_valid       (wb_valid),
                .wb_gpr_we      (wb_gpr_we),
                .wb_gpr_addr    (wb_gpr_addr),
                .wb_gpr_data    (wb_gpr_data),
                .wb_pred_we     (wb_pred_we),
                .wb_pred_addr   (wb_pred_addr),
                .wb_pred_data   (wb_pred_data),
                .br_valid       (x_br_valid),
                .br_target      (x_br_target),
                .br_taken       (x_br_taken),
                .mem_en         (x_mem_en),
                .mem_we         (x_mem_we),
                .mem_shared     (x_mem_shared),
                .mem_pc         (x_mem_pc),
                .mem_inst       (x_mem_inst),
                .mem_rd         (x_mem_rd),
                .mem_lane_addr  (x_mem_addr),
                .mem_lane_wdata (x_mem_wdata),
                .mem_ready      (x_mem_ready),
                .mem_done       (x_mem_done),
                .mem_done_rd    (x_mem_done_rd),
                .mem_done_addr  (x_mem_done_addr),
                .mem_done_rdata (x_mem_done_rdata),
                .mem_done_we    (x_mem_done_we),
                .mem_err        (x_mem_err),
                .mem_err_code   (x_mem_err_code),
                .fpu_req        (f_req[W]),
                .fpu_lane       (f_lane[W]),
                .fpu_op         (f_op[W]),
                .fpu_rm         (f_rm[W]),
                .fpu_src1       (f_src1[W]),
                .fpu_src2       (f_src2[W]),
                .fpu_src3       (f_src3[W]),
                .fpu_ready      (f_ready[W]),
                .fpu_rsp_valid  (f_rsp[W]),
                .fpu_rsp_lane   (f_rsp_lane[W]),
                .fpu_result     (add_return ? add_result : f_result),
                .exu_err        (x_exu_err),
                .exu_err_code   (x_exu_err_code),
                .exu_busy       (x_exu_busy)
            );

            // ---------------- lsu ----------------
            logic [LANES-1:0] mem_eff_mask;
            assign mem_eff_mask = dec_lat.pred_used ? (mask_lat & pred_d) : mask_lat;
            logic [31:0] mem_done_pc_unused, mem_done_inst_unused;
            logic lsu_busy_unused;
            logic [3:0] lsu_conf_unused;
            lsu #(.LANES(LANES)) u_lsu (
                .clk             (clk),
                .rst             (rst),
                .mem_en          (x_mem_en),
                .mem_we          (x_mem_we),
                .mem_shared      (x_mem_shared),
                .mem_pc          (x_mem_pc),
                .mem_inst        (x_mem_inst),
                .mem_rd          (x_mem_rd),
                .eff_mask        (mem_eff_mask),
                .lane_addr       (x_mem_addr),
                .lane_wdata      (x_mem_wdata),
                .mem_ready       (x_mem_ready),
                .smem_req_valid  (w_smem_req_valid[W]),
                .smem_req_we     (w_smem_req_we[W]),
                .smem_lane_en    (w_smem_lane_en[W]),
                .smem_lane_addr  (w_smem_lane_addr[W]),
                .smem_lane_wdata (w_smem_lane_wdata[W]),
                .smem_req_ready  (w_smem_req_ready[W]),
                .smem_rsp_valid  (w_smem_rsp_valid[W]),
                .smem_rsp_data   (w_smem_rsp_data[W]),
                .smem_conflict   (w_smem_conflict[W]),
                .smem_err_align  (smem_err_align),
                .smem_err_oob    (smem_err_oob),
                .gmem_req_valid  (w_gmem_req_valid[W]),
                .gmem_req_we     (w_gmem_req_we[W]),
                .gmem_req_line   (w_gmem_req_line[W]),
                .gmem_req_wen    (w_gmem_req_wen[W]),
                .gmem_req_wdata  (w_gmem_req_wdata[W]),
                .gmem_req_ready  (w_gmem_req_ready[W]),
                .gmem_rsp_valid  (w_gmem_rsp_valid[W]),
                .gmem_rsp_data   (w_gmem_rsp_data[W]),
                .gmem_rsp_err    (w_gmem_rsp_err[W]),
                .mem_done        (x_mem_done),
                .mem_done_rd     (x_mem_done_rd),
                .mem_done_addr   (x_mem_done_addr),
                .mem_done_pc     (mem_done_pc_unused),
                .mem_done_inst   (mem_done_inst_unused),
                .mem_done_we     (x_mem_done_we),
                .mem_done_rdata  (x_mem_done_rdata),
                .mem_err         (x_mem_err),
                .mem_err_code    (x_mem_err_code),
                .mem_busy        (lsu_busy_unused),
                .mem_conflict    (lsu_conf_unused)
            );

            // ---------------- 取指侧错误汇总 ----------------
            logic       err_now;
            logic [3:0] err_code_now;
            logic [31:0] err_pc_now;
            always_comb begin : err_sel
                err_now      = f_err_imem | f_err_simt_ovf | f_err_no_recov | f_err_internal;
                err_code_now = `SMERR_INTERNAL;
                err_pc_now   = f_fault_pc;
                if (f_err_imem)        err_code_now = `SMERR_ILLEGAL_INSTR;
                else if (f_err_simt_ovf) err_code_now = `SMERR_SIMT_OVF;
                else if (f_err_no_recov) err_code_now = `SMERR_NO_RECOV;
            end

            // ---------------- 每 warp 控制 ----------------
            always_ff @(posedge clk) begin
                if (rst) begin
                    wst           <= W_IDLE;
                    dec_lat_vld   <= 1'b0;
                    dec_lat       <= '0;
                    mask_lat      <= '0;
                    stack_empty_lat <= 1'b1;
                    warp_err_pulse[W] <= 1'b0;
                    warp_err_code[W]  <= '0;
                    warp_err_pc[W]    <= '0;
                    dec_in_v      <= 1'b0;
                    latch_pc      <= 32'h0;
                    latch_inst    <= 32'h0;
                    ex_en         <= 1'b0;
                    warp_exit[W]  <= 1'b0;
                    warp_bar[W]   <= 1'b0;
                    warp_done[W]  <= 1'b0;
                end else begin
                    warp_err_pulse[W] <= 1'b0;
                    ex_en        <= 1'b0;
                    warp_exit[W] <= 1'b0;

                    if (launch) begin
                        wst           <= W_IDLE;
                        warp_bar[W]   <= 1'b0;
                        warp_done[W]  <= 1'b0;
                        dec_lat_vld   <= 1'b0;
                        dec_in_v      <= 1'b0;
                        dec_lat       <= '0;
                        ex_en         <= 1'b0;
                    end else if (sm_halt) begin
                        if (!warp_done[W]) wst <= W_EXIT;
                    end else if (err_now) begin
                        // 取指侧的第一处错误(非法指令在 W_EXEC 里判)
                        warp_err_pulse[W] <= 1'b1;
                        warp_err_code[W]  <= err_code_now;
                        warp_err_pc[W]    <= err_pc_now;
                        wst               <= W_EXIT;
                    end else begin
                        unique case (wst)
                            W_IDLE: begin
                                // decode 的输出在本拍有效时直接锁存并发射，省掉 W_DEC 空拍。
                                // decode 仍是寄存器输出；这里只消费它的 valid/dec_info。
                                if (dec_out.valid) begin
                                    dec_in_v    <= 1'b0;
                                    dec_lat     <= dec_info;
                                    dec_lat_vld <= 1'b1;
                                    // 控制类指令由 W_EXEC 处理，不能提前送进 EXU。
                                    if (!dec_info.illegal && !dec_info.is_barrier &&
                                        !dec_info.is_exit && ex_ready)
                                        ex_en <= 1'b1;
                                    wst <= W_EXEC;
                                end else if (fet_out_valid && fet_out_ready) begin
                                    // fetch 握手后继续留在 W_IDLE，等 decode 的 valid。
                                    latch_pc   <= f_pc;
                                    latch_inst <= f_inst;
                                    mask_lat   <= f_inst_mask;
                                    stack_empty_lat <= f_stack_empty;
                                    dec_in_v   <= 1'b1;
                                end
                            end
                            W_EXEC: begin
                                if (dec_lat.illegal) begin
                                    warp_err_pulse[W] <= 1'b1;
                                    warp_err_code[W]  <= `SMERR_ILLEGAL_INSTR;
                                    warp_err_pc[W]    <= dec_lat.pc;
                                    wst               <= W_EXIT;
                                end else if (dec_lat.is_barrier) begin
                                    if (!(&mask_lat) || !stack_empty_lat) begin
                                        warp_err_pulse[W] <= 1'b1;
                                        warp_err_code[W]  <= `SMERR_BAR_DIVERGENT; // BAR_DIVERGENT
                                        warp_err_pc[W]    <= dec_lat.pc;
                                        wst               <= W_EXIT;
                                    end else begin
                                        warp_bar[W] <= 1'b1;
                                        wst         <= W_BAR;
                                    end
                                end else if (dec_lat.is_exit) begin
                                    warp_exit[W] <= 1'b1;
                                    wst          <= W_EXIT;
                                end else if (x_exu_err) begin
                                    warp_err_pulse[W] <= 1'b1;
                                    warp_err_code[W]  <= x_exu_err_code;
                                    warp_err_pc[W]    <= dec_lat.pc;
                                    wst               <= W_EXIT;
                                end else begin
                                    if (ex_ready && !wb_valid && !ex_en) ex_en <= 1'b1;
                                    if (wb_valid) begin
                                        dec_lat_vld <= 1'b0;
                                        wst         <= W_IDLE;
                                    end
                                end
                            end
                            W_BAR: begin
                                // 到齐只发起冲刷。等最后一笔写成功后，才允许越过屏障。
                                if (!bar_hold && flush_commit) begin
                                    wst         <= W_IDLE;
                                    warp_bar[W] <= 1'b0;
                                end
                            end
                            W_EXIT: begin
                                // 出口冲刷排空后才退休(见 flush_commit); 退休后停在
                                // W_RETIRED 等下一次 launch —— 不能继续停在 W_EXIT, 否则会
                                // 反复发起冲刷请求。
                                if (flush_commit) begin
                                    warp_exit[W] <= 1'b0;
                                    warp_done[W] <= 1'b1;
                                    wst          <= W_RETIRED;
                                end else begin
                                    warp_exit[W] <= 1'b1;
                                end
                            end
                            W_RETIRED: begin end
                            default: wst <= W_IDLE;
                        endcase
                    end
                end
            end

            // 只要 warp 还在跑, 就允许 fetch 取指(fetch 自己会在 S_SENT 等我们收)
            assign fet_in_valid = warp_run[W] && !sm_halt;

        end
    endgenerate

    // ======================================================================
    //  屏障与退出: 两者都要先把本 SM 的写缓冲冲刷干净(ISA §2.4/§2.5)
    //    · bar.sync:  全部在跑 warp 到齐 ⇒ 冲刷 ⇒ 放行
    //    · exit:      冲刷完才能退休(否则内核结束时 st.g 还留在 WCB 里,
    //                 host 读回帧缓冲会看到旧值)
    // ======================================================================
    logic             bar_pending;
    logic             bar_hold;
    logic             bar_flush_req;
    logic             exit_flush_req;

    always_comb begin : barrier_all
        integer k;
        bar_hold      = 1'b0;
        bar_flush_req = 1'b0;
        for (k = 0; k < WARPS; k = k + 1) begin
            // 正在退出的 warp 不再参与"到齐"判定, 否则它会把自己或别人卡死
            if (warp_run[k] && !warp_bar[k] && !warp_exit[k]) bar_hold = 1'b1;
        end
        bar_flush_req = !bar_hold && (|warp_bar);
    end

    // 有 warp 已经执行完 exit 但还没退休 ⇒ 先冲刷写缓冲
    assign exit_flush_req = (|warp_exit);

    // 出口冲刷完成的单拍脉冲 ⇒ 放行退休。warp_retire 是每个 warp 的退休脉冲,
    // 由"该 warp 在 W_EXIT 且冲刷已排空"组合得到(不再是第二个 always_ff 去写位图)。
    logic exit_flush_done_p;
    assign exit_flush_done_p = bar_pending && bar_flush_done;
    assign flush_commit    = exit_flush_done_p && !gmem_wr_err;

    genvar gi_ret;
    generate
        for (gi_ret = 0; gi_ret < WARPS; gi_ret = gi_ret + 1) begin : g_retire
            assign warp_retire[gi_ret] = warp_exit[gi_ret] && flush_commit;
        end
    endgenerate

    // ======================================================================
    //  全局: 发射轮转 / 错误 / done / 停机
    // ======================================================================
    logic             bar_flush_done;

    always_ff @(posedge clk) begin
        if (rst) begin
            sm_done     <= 1'b0;
            sm_error    <= 4'd0;
            sm_fault_pc <= 32'h0;
            sm_halt     <= 1'b0;
            warp_run    <= '0;
            bar_pending <= '0;
        end else begin
            sm_done <= 1'b0;

            // 退休只在写缓冲排空后进行(见上面的 exit_flush_req): warp_retire 是单拍脉冲
            warp_run <= warp_run & ~warp_retire;

            if (launch) begin
                warp_run    <= (WARPS'(1) << launch_warps) - WARPS'(1);
                sm_error    <= 4'd0;
                sm_fault_pc <= 32'h0;
                sm_halt     <= 1'b0;
            end

            // 屏障到齐 / 退出 ⇒ 冲刷一次 WCB, 排空后放行
            if ((bar_flush_req || exit_flush_req) && !bar_pending) bar_pending <= 1'b1;
            // 屏障到齐 / 出口冲刷完成 ⇒ 放行(各 warp 的状态位由各自的 FSM 清)
            if (bar_pending && bar_flush_done) bar_pending <= 1'b0;

            // Delayed B errors can coincide with flush_done. No store PC
            // survives merging, so report the reserved non-instruction PC.
            if (err_clr) begin
                sm_error    <= '0;
                sm_fault_pc <= '0;
            end
            if (!sm_halt && !launch) begin
                if (gmem_wr_err) begin
                    sm_error    <= `SMERR_BUS;
                    sm_fault_pc <= 32'hffff_ffff;
                    sm_halt     <= 1'b1;
                end else if (|warp_err_pulse) begin
                    for (int k = WARPS-1; k >= 0; k--) begin
                        if (warp_err_pulse[k]) begin
                            sm_error    <= warp_err_code[k];
                            sm_fault_pc <= warp_err_pc[k];
                        end
                    end
                    sm_halt <= 1'b1;
                end else if (!(|warp_run) && !bar_pending) begin
                    sm_done <= 1'b1;
                end
            end
        end
    end

    assign w_flush_req    = {WARPS{bar_pending}};
    assign bar_flush_done = |w_flush_done;

endmodule
