; Single-row v1 LayerNorm + INT8 pack. Same args as norm_quant.
; r5 is the tile stride: 1 for a one-warp comparison, 4 for one SM.
; Scratch [0,16) partials, [16,20) broadcast, [64,576) row data.
; Each stage rendezvous precedes any reuse of the partials or broadcast.
norm_tree:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 24(r31)
    ld.g r6, 28(r31)
    ld.g r7, 76(r31)
    ld.g r8, 64(r31)
    lui r9, 0x3c000
    tmov r10, tid
    slli r11, r10, 2
    setp.eq p3, r10, r0
    wmov r28, wid
    setp.ne p2, r28, r0
    addi r25, r0, 4
    addi r26, r0, 2
    addi r27, r0, 1

#define TREE_OP fadd
    mov r12, r28
tree_mean:
    slli r21, r12, 7
    add r21, r21, r11
    add r23, r1, r21
    ld.g r13, 0(r23)
    ld.g r14, 32(r23)
    ld.g r15, 64(r23)
    ld.g r16, 96(r23)
    st.s 64(r21), r13
    st.s 96(r21), r14
    st.s 128(r21), r15
    st.s 160(r21), r16
#include "tree32.inc"
    add r12, r12, r5
    setp.ltu p1, r12, r25
    @p1 br.simt tree_mean, tree_mean_join
tree_mean_join:
    bar.sm
    @p2 br.simt tree_mean_ready, tree_mean_ready
#include "tree4.inc"
    @p3 fmul r17, r17, r9
    @p3 st.s 16(r0), r17
tree_mean_ready:
    bar.sm
    ld.s r29, 16(r0)
    mov r12, r28
tree_var:
    slli r21, r12, 7
    add r21, r21, r11
    ld.s r13, 64(r21)
    ld.s r14, 96(r21)
    ld.s r15, 128(r21)
    ld.s r16, 160(r21)
    fsub r13, r13, r29
    fsub r14, r14, r29
    fsub r15, r15, r29
    fsub r16, r16, r29
    st.s 64(r21), r13
    st.s 96(r21), r14
    st.s 128(r21), r15
    st.s 160(r21), r16
    fmul r13, r13, r13
    fmul r14, r14, r14
    fmul r15, r15, r15
    fmul r16, r16, r16
#include "tree32.inc"
    add r12, r12, r5
    setp.ltu p1, r12, r25
    @p1 br.simt tree_var, tree_var_join
tree_var_join:
    bar.sm
    @p2 br.simt tree_var_ready, tree_var_ready
#include "tree4.inc"
    @p3 fmul r17, r17, r9
    @p3 fadd r17, r17, r7
    @p3 fsqrt r17, r17
    @p3 fdiv r17, r8, r17
    @p3 st.s 16(r0), r17
tree_var_ready:
    bar.sm
    ld.s r29, 16(r0)
#undef TREE_OP

#define TREE_OP fmax
    mov r12, r28
tree_affine:
    slli r21, r12, 7
    add r21, r21, r11
    add r23, r3, r21
    add r24, r4, r21
    ld.s r13, 64(r21)
    ld.s r14, 96(r21)
    ld.s r15, 128(r21)
    ld.s r16, 160(r21)
    fmul r13, r13, r29
    fmul r14, r14, r29
    fmul r15, r15, r29
    fmul r16, r16, r29
    ld.g r17, 0(r23)
    ld.g r18, 32(r23)
    ld.g r19, 64(r23)
    ld.g r20, 96(r23)
    fmul r13, r13, r17
    fmul r14, r14, r18
    fmul r15, r15, r19
    fmul r16, r16, r20
    ld.g r17, 0(r24)
    ld.g r18, 32(r24)
    ld.g r19, 64(r24)
    ld.g r20, 96(r24)
    fadd r13, r13, r17
    fadd r14, r14, r18
    fadd r15, r15, r19
    fadd r16, r16, r20
    st.s 64(r21), r13
    st.s 96(r21), r14
    st.s 128(r21), r15
    st.s 160(r21), r16
    slli r13, r13, 1
    srli r13, r13, 1
    slli r14, r14, 1
    srli r14, r14, 1
    slli r15, r15, 1
    srli r15, r15, 1
    slli r16, r16, 1
    srli r16, r16, 1
#include "tree32.inc"
    add r12, r12, r5
    setp.ltu p1, r12, r25
    @p1 br.simt tree_affine, tree_peak_join
tree_peak_join:
    bar.sm
    @p2 br.simt tree_peak_ready, tree_peak_ready
#include "tree4.inc"
    ld.g r18, 80(r31)
    @p3 fdiv r17, r17, r18
    setp.feq p1, r17, r0
    @p1 mov r17, r8
    @p3 st.s 16(r0), r17
    @p3 st.g 0(r6), r17
tree_peak_ready:
    bar.sm
#undef TREE_OP

    ld.s r15, 16(r0)
    ld.g r7, 72(r31)
    mov r12, r28
    slli r30, r10, 4
    add r2, r2, r11
tree_pack:
    slli r21, r12, 7
    add r21, r21, r30
    ld.s r16, 64(r21)
    ld.s r17, 68(r21)
    ld.s r18, 72(r21)
    ld.s r19, 76(r21)
#include "pack.inc"
    slli r23, r12, 5
    add r23, r23, r2
    st.g 0(r23), r16
    add r12, r12, r5
    setp.ltu p1, r12, r25
    @p1 br.simt tree_pack, tree_end
tree_end:
    exit
