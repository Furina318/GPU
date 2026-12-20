; Single resident SGK1 image. One warp owns the shared reduction workspace.
; The entry table must match Op in sm_forward.hpp. All offsets are bytes.
j embed
j norm
j quant
j post
j gelu
j attention

; ids, embedding INT8, embedding scales, position, X, rows, width
embed:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 24(r31)
    tmov r8, tid
    slli r9, r8, 2
    add r4, r4, r9
    add r5, r5, r9
    andi r10, r8, -4
    andi r11, r8, 3
    slli r11, r11, 3
embed_row:
    ld.g r12, 0(r1)
    imad r13, r12, r7, r2
    add r13, r13, r10
    slli r12, r12, 2
    add r12, r12, r3
    ld.g r14, 0(r12)
    mov r15, r7
embed_group:
    ld.g r16, 0(r13)
    ld.g r17, 0(r4)
    srl r16, r16, r11
    slli r16, r16, 24
    srai r16, r16, 24
    i2f r16, r16
    fmul r16, r16, r14
    fadd r16, r16, r17
    st.g 0(r5), r16
    addi r13, r13, 8
    addi r4, r4, 32
    addi r5, r5, 32
    addi r15, r15, -8
    setp.ne p1, r15, r0
    @p1 br.simt embed_group, embed_next
embed_next:
    addi r1, r1, 4
    addi r6, r6, -1
    setp.ne p1, r6, r0
    @p1 br.simt embed_row, embed_end
embed_end:
    exit

; X, normalized, gamma, beta, rows, width
; Stage raw then centered inputs in shared memory [32,544).
norm:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 76(r31)
    ld.g r8, 64(r31)
    tmov r9, tid
    slli r9, r9, 2
    add r1, r1, r9
    add r2, r2, r9
    i2f r10, r6
    slli r6, r6, 2
    add r11, r6, r9
    mov r21, r0
norm_row:
    mov r20, r0
    mov r12, r9
mean_loop:
    ld.g r13, 0(r1)
    st.s 32(r12), r13
    st.s 0(r9), r13
#include "sum8.inc"
    addi r1, r1, 32
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt mean_loop, variance
variance:
    fdiv r14, r20, r10
    mov r20, r0
    mov r12, r9
var_loop:
    ld.s r13, 32(r12)
    fsub r13, r13, r14
    st.s 32(r12), r13
    fmul r15, r13, r13
    st.s 0(r9), r15
#include "sum8.inc"
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt var_loop, affine
affine:
    fdiv r14, r20, r10
    fadd r14, r14, r7
    fsqrt r14, r14
    fdiv r14, r8, r14
    mov r12, r9
affine_loop:
    add r15, r3, r12
    add r16, r4, r12
    ld.g r17, 0(r15)
    ld.g r18, 0(r16)
    ld.s r13, 32(r12)
    fmul r13, r13, r14
    fmul r13, r13, r17
    fadd r13, r13, r18
    st.g 0(r2), r13
    addi r2, r2, 32
    addi r12, r12, 32
    setp.ne p1, r12, r11
    @p1 br.simt affine_loop, norm_next
norm_next:
    addi r5, r5, -1
    setp.ne p1, r5, r0
    @p1 br.simt norm_row, norm_end
norm_end:
    exit

; input, packed A, row scales, rows, K. K multiple of 32.
; One writer per packed word. Adding 1.5*2^23 rounds to nearest even.
quant:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 80(r31)
    ld.g r7, 72(r31)
    ld.g r8, 64(r31)
    tmov r9, tid
    slli r9, r9, 2
    add r1, r1, r9
    add r2, r2, r9
    slli r10, r9, 2
    slli r11, r5, 2
    add r12, r9, r11
    add r13, r10, r11
    setp.eq p3, r9, r0
quant_row:
    mov r14, r9
    mov r15, r0
peak_loop:
    ld.g r16, 0(r1)
    st.s 32(r14), r16
    slli r16, r16, 1
    srli r16, r16, 1
    fmax r15, r15, r16
    addi r1, r1, 32
    addi r14, r14, 32
    setp.ne p1, r14, r12
    @p1 br.simt peak_loop, peak_reduce
peak_reduce:
    st.s 0(r9), r15
    mov r14, r0
peak_lane:
    ld.s r16, 0(r14)
    fmax r15, r15, r16
    addi r14, r14, 4
    slti r16, r14, 32
    setp.ne p1, r16, r0
    @p1 br.simt peak_lane, quant_scale
quant_scale:
    fdiv r15, r15, r6
    setp.feq p1, r15, r0
    @p1 mov r15, r8
    @p3 st.g 0(r3), r15
    mov r14, r10
pack_loop:
    ld.s r16, 32(r14)
    ld.s r17, 36(r14)
    ld.s r18, 40(r14)
    ld.s r19, 44(r14)
    fdiv r16, r16, r15
    fdiv r17, r17, r15
    fdiv r18, r18, r15
    fdiv r19, r19, r15
    fadd r16, r16, r7
    fadd r17, r17, r7
    fadd r18, r18, r7
    fadd r19, r19, r7
    andi r16, r16, 255
    andi r17, r17, 255
    andi r18, r18, 255
    slli r17, r17, 8
    slli r18, r18, 16
    slli r19, r19, 24
    or r16, r16, r17
    or r18, r18, r19
    or r16, r16, r18
    st.g 0(r2), r16
    addi r2, r2, 32
    addi r14, r14, 128
    setp.ne p1, r14, r13
    @p1 br.simt pack_loop, quant_next
quant_next:
    addi r3, r3, 4
    addi r4, r4, -1
    setp.ne p1, r4, r0
    @p1 br.simt quant_row, quant_end
quant_end:
    exit

; INT32 C, activation scales, weight scales, bias or 0, residual or 0, output, rows, N
post:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 24(r31)
    ld.g r8, 28(r31)
    setp.ne p2, r4, r0
    setp.ne p3, r5, r0
    tmov r9, tid
    slli r9, r9, 2
    add r1, r1, r9
    add r5, r5, r9
    add r6, r6, r9
    slli r8, r8, 2
    add r8, r8, r9
post_row:
    ld.g r10, 0(r2)
    mov r11, r9
post_group:
    add r12, r3, r11
    add r13, r4, r11
    ld.g r14, 0(r1)
    ld.g r15, 0(r12)
    @p2 ld.g r16, 0(r13)
    @p3 ld.g r17, 0(r5)
    i2f r14, r14
    fmul r14, r14, r10
    fmul r14, r14, r15
    @p2 fadd r14, r14, r16
    @p3 fadd r14, r14, r17
    st.g 0(r6), r14
    addi r1, r1, 32
    addi r5, r5, 32
    addi r6, r6, 32
    addi r11, r11, 32
    setp.ne p1, r11, r8
    @p1 br.simt post_group, post_next
post_next:
    addi r2, r2, 4
    addi r7, r7, -1
    setp.ne p1, r7, r0
    @p1 br.simt post_row, post_end
post_end:
    exit

; In-place GELU, count multiple of 8. tanh via exp(-2*abs(z)).
gelu:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 84(r31)
    ld.g r4, 88(r31)
    ld.g r5, 68(r31)
    ld.g r6, 64(r31)
    tmov r7, tid
    slli r7, r7, 2
    add r1, r1, r7
gelu_loop:
    ld.g r8, 0(r1)
    fmul r9, r3, r8
    fmul r9, r9, r8
    fmul r9, r9, r8
    fadd r9, r9, r8
    fmul r9, r9, r4
    setp.flt p2, r9, r0
    fadd r24, r9, r9
    @!p2 fsub r24, r0, r24
#include "exp.inc"
    fsub r10, r6, r24
    fadd r11, r6, r24
    fdiv r10, r10, r11
    @p2 fsub r10, r0, r10
    fadd r10, r6, r10
    fmul r8, r5, r8
    fmul r8, r8, r10
    st.g 0(r1), r8
    addi r1, r1, 32
    addi r2, r2, -8
    setp.ne p1, r2, r0
    @p1 br.simt gelu_loop, gelu_end
gelu_end:
    exit

; One head. Q base, K cache, V cache, output base, first position, rows,
; model width bytes, head width bytes, 1/sqrt(head width).
; Shared [0,32) reduction, [32,160) Q, [256,768) scores.
attention:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    ld.g r6, 20(r31)
    ld.g r7, 24(r31)
    ld.g r8, 28(r31)
    ld.g r9, 32(r31)
    tmov r10, tid
    slli r10, r10, 2
    setp.eq p3, r10, r0
    addi r11, r0, 128
    slli r11, r11, 1
    mov r21, r0
attn_row:
    mul r12, r5, r8
    add r13, r2, r12
    add r14, r3, r12
    mov r15, r10
save_kv:
    add r16, r1, r15
    ld.g r17, 0(r16)
    st.s 32(r15), r17
    add r16, r16, r7
    ld.g r17, 0(r16)
    add r16, r16, r7
    ld.g r18, 0(r16)
    add r16, r13, r15
    st.g 0(r16), r17
    add r16, r14, r15
    st.g 0(r16), r18
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt save_kv, scores
scores:
    addi r5, r5, 1
    slli r12, r5, 2
    add r12, r12, r11
    mov r13, r2
    mov r14, r11
    lui r19, -2048
score_position:
    mov r15, r10
    mov r20, r0
score_group:
    add r16, r13, r15
    ld.g r17, 0(r16)
    ld.s r18, 32(r15)
    fmul r17, r17, r18
    st.s 0(r10), r17
#include "sum8.inc"
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt score_group, score_store
score_store:
    fmul r20, r20, r9
    fmax r19, r19, r20
    @p3 st.s 0(r14), r20
    add r13, r13, r8
    addi r14, r14, 4
    setp.ne p1, r14, r12
    @p1 br.simt score_position, softmax
softmax:
    mov r14, r11
    mov r20, r0
exp_group:
    add r16, r14, r10
    setp.ltu p2, r16, r12
    mov r24, r19
    @p2 ld.s r24, 0(r16)
    fsub r24, r24, r19
#include "exp.inc"
    @!p2 mov r24, r0
    st.s 0(r16), r24
    st.s 0(r10), r24
#include "sum8.inc"
    addi r14, r14, 32
    setp.ltu p1, r14, r12
    @p1 br.simt exp_group, weighted
weighted:
    mov r15, r10
value_group:
    mov r14, r11
    add r13, r3, r15
    mov r17, r0
value_position:
    ld.s r16, 0(r14)
    fdiv r16, r16, r20
    ld.g r18, 0(r13)
    fmul r16, r16, r18
    fadd r17, r17, r16
    add r13, r13, r8
    addi r14, r14, 4
    setp.ne p1, r14, r12
    @p1 br.simt value_position, value_store
value_store:
    add r16, r4, r15
    st.g 0(r16), r17
    addi r15, r15, 32
    setp.ltu p1, r15, r8
    @p1 br.simt value_group, attn_next
attn_next:
    add r1, r1, r7
    add r1, r1, r7
    add r1, r1, r7
    add r4, r4, r7
    addi r6, r6, -1
    setp.ne p1, r6, r0
    @p1 br.simt attn_row, attn_end
attn_end:
    exit
