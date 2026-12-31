`include "defines.vh"

// One queued request per warp. Process one global line or up to eight
// distinct shared banks at a time, reusing the gather/scatter crossbars.
module tiny_lsu #(
    parameter int WARPS = `WARPS_PER_SM,
    localparam int WW = $clog2(WARPS)
) (
    input wire clk, rst, start, store, shared_op, halt,
    input wire [WW-1:0] owner,
    input wire [7:0] mask,
    input wire [7:0][31:0] addr, data,
    output wire busy, done, done_store,
    output logic [WW-1:0] dest,
    output logic [7:0][31:0] result,
    output logic [3:0] error,
    output wire req,
    output logic writing,
    output logic [26:0] line,
    output logic [7:0] words,
    output logic [7:0][31:0] payload,
    input wire accepted, response, bus_error,
    input wire [7:0][31:0] returned
);
    typedef enum logic [2:0] {IDLE, SELECT_LINE, PACK, ISSUE, WAIT_RSP, LOCAL, DONE} state_t;
    state_t state;
    logic [WARPS-1:0] queued;
    wire [WW-1:0] pick;
    wire take = state == IDLE && |queued && !halt;
    tiny_rr #(WARPS) arb (.clk, .rst, .requests(queued), .take, .grant(pick));
    typedef struct packed {
        logic wr, local_op;
        logic [7:0] enable;
        logic [7:0][31:0] address, value;
    } request_t;
    request_t queue [WARPS];
    logic local_op;
    logic [7:0][31:0] address, value;
    logic [7:0] pending, group;
    assign req = state == ISSUE;
    // Detach single-line loads. The external port returns in AR order,
    // so a tag needs only the warp and the word index for each lane.
    // Split loads keep exclusive use of the gather register until complete.
    logic [WW-1:0] current, head, tail, reply_warp;
    logic [WW:0] count;
    logic [WW-1:0] owners [WARPS];
    logic [7:0][2:0] offsets [WARPS];
    logic split, reply, reply_error;
    logic [3:0] fault_q;
    wire outstanding = |count;
    wire returning = response && outstanding;
    wire detach = state == ISSUE && accepted && !writing && !split;
    assign busy = state != IDLE || |queued || outstanding || reply;
    assign done = reply || state == DONE;
    assign done_store = !reply && writing;
    assign dest = reply ? reply_warp : current;
    assign error = reply ? (reply_error ? `SMERR_BUS : 4'b0) : fault_q;
    always_ff @(posedge clk) begin
        if (rst) begin
            count <= 0;
            head <= 0;
            tail <= 0;
            reply <= 0;
        end else begin
            reply <= returning;
            count <= count + (WW+1)'(detach) - (WW+1)'(returning);
            if (detach) begin
                owners[tail] <= current;
                for (int i=0; i<8; i++) offsets[tail][i] <= address[i][4:2];
                tail <= tail + 1'b1;
            end
            if (returning) begin
                reply_warp <= owners[head];
                reply_error <= bus_error;
                head <= head + 1'b1;
            end
        end
    end
    always_ff @(posedge clk) begin
        // Discard unissued requests on fault. Do not withdraw a VALID
        // that has already been presented to the line interface.
        if (rst || halt) queued <= '0;
        else begin
            if (start) begin
                queue[owner] <= {store,shared_op,mask,addr,data};
                queued[owner] <= 1;
            end
            if (take) begin
                queued[pick] <= 0;
                current <= pick;
                {writing,local_op,address,value} <= {queue[pick].wr,queue[pick].local_op,
                                                      queue[pick].address,queue[pick].value};
            end
        end
    end

    // Validate all active lanes before issuing any transfer. A balanced
    // tree selects the lowest remaining global line, including 0xffffffe0.
    wire [7:0] unaligned, forbidden, invalid;
    wire [26:0] rows [8];
    wire [26:0] pairs [4];
    wire [26:0] halves [2];
    function automatic logic [26:0] lower(input logic [26:0] x, y);
        lower = x < y ? x : y;
    endfunction
    for (genvar i=0; i<8; i++) begin : check
        wire mmio, unmapped, writable;
        /* verilator lint_off PINCONNECTEMPTY */
        mem_map map (.addr(address[i]), .is_store(writing), .region(), .writable,
                     .err_mmio(mmio), .err_no_region(unmapped));
        /* verilator lint_on PINCONNECTEMPTY */
        assign unaligned[i] = pending[i] && |address[i][1:0];
        assign forbidden[i] = pending[i] && !local_op && mmio;
        assign invalid[i] = pending[i] && (local_op ? address[i] >= `SHARED_MEM_SIZE :
                                           unmapped || (writing && !writable));
        assign rows[i] = pending[i] ? address[i][31:5] : '1;
    end
    for (genvar i=0; i<4; i++) begin : min_pair
        assign pairs[i] = lower(rows[2*i],rows[2*i+1]);
    end
    for (genvar i=0; i<2; i++) begin : min_half
        assign halves[i] = lower(pairs[2*i],pairs[2*i+1]);
    end
    wire [3:0] fault = |unaligned ? `SMERR_BAD_ALIGN :
                       |forbidden ? `SMERR_MMIO_ACCESS :
                       |invalid ? `SMERR_NO_MEM_REGION : 0;

    // Global duplicates choose the highest lane. Shared banks choose
    // the lowest lane, broadcasting its address to all matching lanes.
    logic [7:0][8:0] bank_row;
    logic [7:0][31:0] packed_data;
    logic [7:0] selected, enables;
    always_comb begin
        bank_row = '0;
        packed_data = '0;
        enables = 0;
        selected = 0;
        for (int i=0; i<8; i++) begin
            if (pending[i] && (local_op || address[i][31:5] == line)) begin
                if (!local_op || !enables[address[i][4:2]]) begin
                    bank_row[address[i][4:2]] = address[i][13:5];
                    packed_data[address[i][4:2]] = value[i];
                    enables[address[i][4:2]] = 1;
                end
                selected[i] = !local_op || bank_row[address[i][4:2]] == address[i][13:5];
            end
        end
    end

    // Clear only the validity bits after reset, in parallel across banks.
    logic [3:0] sweep;
    always_ff @(posedge clk) begin
        if (rst) sweep <= 0;
        else if (!sweep[3]) sweep <= sweep + 1'b1;
    end
    wire [7:0][31:0] local_data;
    for (genvar b=0; b<8; b++) begin : banks
        (* ram_style = "block" *) logic [31:0] ram [0:511];
        logic [63:0] valid [0:7];
        wire [8:0] row = bank_row[b];
        wire [63:0] bits = valid[row[8:6]];
        wire access = state == PACK && local_op && sweep[3] && enables[b];
        logic [31:0] read_data;
        logic initialized;
        always_ff @(posedge clk) begin
            if (!sweep[3]) valid[sweep[2:0]] <= 0;
            else if (access && writing) valid[row[8:6]] <= bits | (64'b1 << row[5:0]);
            if (access && writing) ram[row] <= packed_data[b];
            if (access && !writing) begin
                read_data <= ram[row];
                initialized <= bits[row[5:0]];
            end
        end
        assign local_data[b] = initialized ? read_data : 0;
    end

    wire [7:0][31:0] incoming = returning || !local_op ? returned : local_data;
    wire [7:0] left = pending & ~group;
    wire multi = |(pending & ~selected);
    wire wait_gather = !writing && outstanding && (local_op || multi);
    // A detached response can coincide with the completion of a store.
    // Hold DONE until the shared writeback port is free.
    always_ff @(posedge clk) begin
        for (int i=0; i<8; i++) begin
            if (returning || ((state == LOCAL || (state == WAIT_RSP && response)) && group[i]))
                result[i] <= incoming[returning ? offsets[head][i] : address[i][4:2]];
        end
    end
    always_ff @(posedge clk) begin
        if (rst) begin
            state <= IDLE;
            fault_q <= 0;
        end else case (state)
            IDLE: if (take) begin
                pending <= queue[pick].enable;
                fault_q <= 0;
                split <= 0;
                state <= |queue[pick].enable ? SELECT_LINE : DONE;
            end
            SELECT_LINE: begin
                fault_q <= fault;
                line <= lower(halves[0],halves[1]);
                state <= fault != 0 ? DONE : PACK;
            end
            PACK: if ((!local_op || sweep[3]) && !wait_gather) begin
                words <= enables;
                group <= selected;
                payload <= packed_data;
                if (multi) split <= 1;
                state <= local_op ? LOCAL : ISSUE;
            end
            ISSUE: if (accepted) begin
                if (writing) begin
                    pending <= left;
                    state <= |left ? SELECT_LINE : DONE;
                end else state <= split ? WAIT_RSP : IDLE;
            end
            LOCAL, WAIT_RSP: if (local_op || response) begin
                if (!local_op && bus_error) begin
                    fault_q <= `SMERR_BUS;
                    state <= DONE;
                end else begin
                    pending <= left;
                    state <= |left ? (local_op ? PACK : SELECT_LINE) : DONE;
                end
            end
            DONE: if (!reply) state <= IDLE;
            default: state <= IDLE;
        endcase
    end
endmodule
