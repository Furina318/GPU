`include "defines.vh"

// Interleaved fetch/decode/execute, one outstanding instruction per warp.
module tiny_core import core_pkg::*; #(
    parameter int WARPS = `WARPS_PER_SM,
    parameter int LANES = `WARP_SIZE,
    parameter int DIV_SLOTS = 1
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

    // Global memory line interface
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

    localparam int WW = $clog2(WARPS);
    typedef enum logic [1:0] {IDLE, RUN, FLUSH, FAULT} state_t;
    state_t state;
    logic [WARPS-1:0] active, waiting, inflight;
    wire [WARPS-1:0] eligible = active & ~waiting & ~inflight;
    wire [WW-1:0] pick, math_warp, mem_warp;
    logic [WW-1:0] decode_warp, exec_warp;
    logic [31:0] decode_pc;
    logic [LANES-1:0] decode_mask, exec_mask;
    logic decode_empty, exec_empty, imem_rsp, exec_slot;
    handshake dec_in, dec_out;
    dec_info_t dec;

    // A memory completion cannot be stalled. The math unit retains
    // completed vectors. Only a simultaneous ALU write needs a pipeline hold.
    wire mem_done, mem_write, mem_store_done, math_valid;
    wire [3:0] mem_error;
    wire mem_wb = mem_done && !mem_store_done && mem_error == 0;
    wire math_wb = math_valid && !mem_wb;
    wire is_mem = dec.is_load || dec.is_store;
    wire is_math = dec.mdu_en || dec.imad_en || dec.fpu_en;
    wire fast = !is_mem && !is_math;
    wire hold = exec_slot && fast && dec.wr_gpr && (mem_wb || math_wb);
    wire bad_bar = dec.is_barrier && (!exec_empty || !(&exec_mask));
    wire exec_valid = state == RUN && dec_out.valid && !hold;
    wire exec_error = exec_valid && (dec.illegal || bad_bar);
    wire issue = exec_valid && !exec_error && !gmem_wr_err && !(mem_done && |mem_error);
    wire branch = issue && dec.is_branch;
    wire fetch = state == RUN && |eligible && !hold && !branch;
    wire [31:0] pc, insn;
    wire [LANES-1:0] mask, pred;
    wire read_en, empty, bad_pc, missing, overflow;
    tiny_rr #(WARPS) scheduler (.clk, .rst(rst || launch), .requests(eligible),
                               .take(fetch), .grant(pick));
    tiny_front #(.WARPS(WARPS), .LANES(LANES)) front (
        .clk, .rst, .launch, .launch_pc, .owner(branch ? exec_warp : pick),
        .exec_warp, .exec_pc(dec.pc), .fetch, .advance(issue && !branch),
        .ipdom(dec.is_ipdom), .ipdom_pc(dec.pc + dec.imm),
        .branch, .target(dec.br_target), .taken(pred),
        .pc, .mask, .empty, .read_en, .bad_pc, .missing, .overflow
    );
    instr_mem u_imem (
        .clk, .rst, .load_en(sram_load_en), .load_bank(sram_load_bank),
        .load_addr(sram_load_addr), .load_data(sram_load_data), .load_last(sram_load_last),
        .load_done(sram_load_done), .err_ovf(sram_load_ovf), .fetch_en(read_en), .fetch_bank,
        .fetch_addr(pc[`CLOG_INSTR+1:2]), .fetch_data(insn)
    );
    assign dec_in.valid = imem_rsp;
    assign dec_in.ready = !hold;
    decode u_decode (.clk, .rst, .dec_in, .dec_out, .in_pc(decode_pc),
                     .in_inst(insn), .dec_info(dec));
    always_ff @(posedge clk) begin
        if (rst) begin
            imem_rsp <= 0;
            exec_slot <= 0;
        end
        else if (!hold) begin
            imem_rsp <= read_en;
            exec_slot <= imem_rsp;
            decode_warp <= pick;
            decode_pc <= pc;
            decode_mask <= mask;
            decode_empty <= empty;
            exec_warp <= decode_warp;
            exec_mask <= decode_mask;
            exec_empty <= decode_empty;
        end
    end

    typedef logic [LANES-1:0][31:0] vector_t;
    vector_t a, b, c, alu_result, math_result, mem_result;
    wire [LANES-1:0] pred_result;
    wire [LANES-1:0] eff_mask = dec.pred_used ? exec_mask & pred : exec_mask;
    logic [LANES-1:0] saved_mask [WARPS];
    logic [4:0] saved_rd [WARPS];
    logic [31:0] saved_pc [WARPS];
    wire [WW-1:0] wb_warp = mem_wb ? mem_warp : math_wb ? math_warp : exec_warp;
    wire [4:0] rd = mem_wb || math_wb ? saved_rd[wb_warp] : dec.rd;
    wire [LANES-1:0] wb_mask = mem_wb || math_wb ? saved_mask[wb_warp] : eff_mask;
    wire [LANES-1:0][31:0] wb_data = mem_wb ? mem_result : math_wb ? math_result : alu_result;
    wire write_en = state == RUN && rd != 0 &&
                    (mem_wb || math_wb || (issue && fast && dec.wr_gpr));
    always_ff @(posedge clk) begin
        if (issue && !fast) begin
            saved_mask[exec_warp] <= eff_mask;
            saved_rd[exec_warp] <= dec.rd;
            saved_pc[exec_warp] <= dec.pc;
        end
    end

    // Launch invalidates words instead of clearing the 128 BRAM rows.
    // Latch validity alongside each synchronous operand. The scoreboard
    // prevents simultaneous read and write of the same warp.
    wire [2:0][4:0] src = {insn[31:27], insn[24:20], insn[19:15]};
    for (genvar l=0; l<LANES; l++) begin : regs
        logic [WARPS*32-1:0] initialized;
        logic [WARPS-1:0][3:0] predicates;
        wire [WW+4:0] dst = {wb_warp,rd};
        wire write_lane = write_en && wb_mask[l];
        always_ff @(posedge clk) begin
            if (launch) begin
                initialized <= '0;
                predicates <= {WARPS{4'b0001}};
            end else begin
                if (write_lane) initialized[dst] <= 1;
                if (issue && dec.setp_en && eff_mask[l])
                    for (int j=0; j<3; j++)
                        if (dec.setp_pdst[j]) predicates[exec_warp][j+1] <= pred_result[l];
            end
        end
        assign pred[l] = predicates[exec_warp][dec.pred_psel] ^ dec.pred_inv;
        wire [2:0][31:0] operand;
        for (genvar p=0; p<3; p++) begin : ports
            (* ram_style = "block" *) logic [31:0] gpr [0:WARPS*32-1];
            wire [WW+4:0] index = {decode_warp,src[p]};
            logic [31:0] value;
            logic live;
            always_ff @(posedge clk) begin
                if (write_lane) gpr[dst] <= wb_data[l];
                if (imem_rsp && !hold) begin
                    value <= gpr[index];
                    live <= initialized[index];
                end
            end
            assign operand[p] = live ? value : '0;
        end
        assign {c[l],b[l],a[l]} = operand;
    end

    tiny_alu #(.LANES(LANES)) u_alu (
        .dec, .wid(warp_base + 3'(exec_warp)), .mask(eff_mask), .a, .b,
        .result(alu_result), .predicates(pred_result)
    );
    tiny_math #(.WARPS(WARPS), .LANES(LANES), .DIV_SLOTS(DIV_SLOTS)) u_math (
        .clk, .rst, .start(issue && is_math), .owner(exec_warp), .mask(eff_mask),
        .a, .b, .c, .fp(dec.fpu_en), .fold(dec.fpu_en && dec.fmt == FMT_R && dec.funct3 == 2),
        .imad(dec.imad_en), .m_op(dec.mdu_op), .f_op(dec.fpu_op), .rm(dec.frm),
        .valid(math_valid), .ready(!mem_wb), .dest(math_warp), .result(math_result)
    );

    wire request, lsu_busy;
    assign gmem_rd_valid = request && !mem_write;
    assign gmem_wr_valid = request && mem_write;
    assign gmem_wr_line = gmem_rd_line;
    assign gmem_wr_wen = gmem_rd_wen;
    assign mem_busy = lsu_busy || flush_req;
    tiny_lsu #(.WARPS(WARPS)) u_lsu (
        .clk, .rst, .start(issue && is_mem), .owner(exec_warp),
        .halt(state == FAULT || gmem_wr_err || exec_error || bad_pc || missing || overflow),
        .store(dec.is_store), .shared_op(dec.is_shared), .mask(eff_mask),
        .addr(alu_result), .data(b), .busy(lsu_busy), .done(mem_done), .done_store(mem_store_done),
        .dest(mem_warp), .result(mem_result), .error(mem_error),
        .req(request), .writing(mem_write), .line(gmem_rd_line), .words(gmem_rd_wen),
        .payload(gmem_wr_wdata), .accepted(mem_write ? gmem_wr_ready : gmem_rd_ready),
        .response(gmem_rsp_valid), .returned(gmem_rsp_data), .bus_error(gmem_rsp_err)
    );
    wire _unused = &{1'b0,gmem_rsp_line,dec_out.ready};
    assign flush_req = state == FLUSH;

    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            sm_done <= 0;
            sm_error <= 0;
            sm_fault_pc <= 0;
            active <= '0;
            waiting <= '0;
            inflight <= '0;
        end else if (launch && state == IDLE) begin
            active <= (WARPS'(1) << launch_warps) - 1'b1;
            waiting <= '0;
            inflight <= '0;
            sm_done <= 0;
            state <= RUN;
        end else if (state == FAULT) begin
            if (err_clr) begin
                sm_error <= 0;
                sm_fault_pc <= 0;
            end
        end else if (gmem_wr_err || (mem_done && |mem_error) || exec_error ||
                     missing || overflow || bad_pc) begin
            state <= FAULT;
            sm_done <= 0;
            if (gmem_wr_err) begin
                sm_error <= `SMERR_BUS;
                sm_fault_pc <= '1;
            end else if (mem_done && |mem_error) begin
                sm_error <= mem_error;
                sm_fault_pc <= saved_pc[mem_warp];
            end else begin
                sm_fault_pc <= bad_pc && !exec_error ? pc : dec.pc;
                if (exec_error) sm_error <= dec.illegal ? `SMERR_ILLEGAL_INSTR : `SMERR_BAR_DIVERGENT;
                else if (missing) sm_error <= `SMERR_NO_RECOV;
                else if (overflow) sm_error <= `SMERR_SIMT_OVF;
                else sm_error <= `SMERR_ILLEGAL_INSTR;
            end
        end else case (state)
            IDLE: sm_done <= 1;
            RUN: begin
                if (read_en) inflight[pick] <= 1;
                if (mem_done) inflight[mem_warp] <= 0;
                if (math_wb) inflight[math_warp] <= 0;
                if (issue && fast) begin
                    inflight[exec_warp] <= 0;
                    if (dec.is_exit) active[exec_warp] <= 0;
                    if (dec.is_barrier) waiting[exec_warp] <= 1;
                end
                if (active == waiting && !(|inflight)) state <= FLUSH;
            end
            FLUSH: if (flush_done) begin
                waiting <= '0;
                state <= |active ? RUN : IDLE;
            end
            default: state <= FAULT;
        endcase
    end
endmodule
