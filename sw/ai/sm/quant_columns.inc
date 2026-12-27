; Single row. args = input, packed A, scale, width, peak vector.
; 512 columns: eight warps each pack 64 values. The previous post_gelu
; launch published eight maxima, which both SMs can read without a barrier.
; 128 columns: four warps within SM0 each scan and pack 32 values.
quant_columns:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r6, 80(r31)
    ld.g r7, 72(r31)
    ld.g r8, 64(r31)
    wmov r24, wid
    tmov r9, tid
    setp.eq p3, r9, r0
    or r12, r24, r9
    setp.eq p2, r12, r0
    slli r9, r9, 2
    andi r21, r24, 3
    slli r21, r21, 8
    ; Each warp uses [slot*256, slot*256+128). The four peak words
    ; occupy [128,144), outside all private regions.
    add r22, r9, r21
    xori r23, r22, 4
    xori r25, r22, 8
    xori r26, r22, 12
    addi r12, r0, 128
    setp.eq p1, r4, r12
    @p1 br.simt columns_scan, columns_scale

    ld.g r4, 16(r31)
    add r4, r4, r9
    ld.g r15, 0(r4)
    reduce.max.f32 r15, r15, r0
    slli r11, r24, 6
    addi r13, r0, 2
    j columns_scale

columns_scan:
    slli r11, r24, 5
    slli r20, r11, 2
    add r20, r1, r20
    add r20, r20, r9
    ld.g r16, 0(r20)
    ld.g r17, 32(r20)
    ld.g r18, 64(r20)
    ld.g r19, 96(r20)
columns_local:
    st.s 0(r22), r16
    st.s 32(r23), r17
    st.s 64(r25), r18
    st.s 96(r26), r19
    slli r16, r16, 1
    srli r16, r16, 1
    slli r17, r17, 1
    srli r17, r17, 1
    slli r18, r18, 1
    srli r18, r18, 1
    slli r19, r19, 1
    srli r19, r19, 1
    fmax r16, r16, r17
    fmax r18, r18, r19
    fmax r16, r16, r18
    reduce.max.f32 r15, r16, r0
    slli r20, r24, 2
    @p3 st.s 128(r20), r15
    bar.sm
    addi r20, r0, 16
    setp.ltu p1, r9, r20
    mov r15, r0
    @p1 ld.s r15, 128(r9)
    @p1 reduce.max.f32 r15, r15, r0
    addi r13, r0, 1

columns_scale:
    @p3 fdiv r15, r15, r6
    shfl.idx r15, r15, r0
    setp.feq p1, r15, r0
    @p1 mov r15, r8
    @p2 st.g 0(r3), r15
    add r2, r2, r11
    add r2, r2, r9
    slli r11, r11, 2
    add r1, r1, r11
    add r1, r1, r9
    ; XOR the row index into the bank bits. Both strip stores and the
    ; four adjacent loads per packed word use eight different banks.
    slli r14, r9, 2
    srli r11, r9, 3
    slli r11, r11, 2
    xor r14, r14, r11
    add r14, r14, r21
    addi r20, r0, 1
    setp.eq p1, r13, r20
    @p1 br.simt columns_ready, columns_end
columns_pack:
    ld.g r16, 0(r1)
    ld.g r17, 32(r1)
    ld.g r18, 64(r1)
    ld.g r19, 96(r1)
    st.s 0(r22), r16
    st.s 32(r23), r17
    st.s 64(r25), r18
    st.s 96(r26), r19
columns_ready:
    ld.s r16, 0(r14)
    xori r20, r14, 4
    ld.s r17, 0(r20)
    xori r20, r14, 8
    ld.s r18, 0(r20)
    xori r20, r14, 12
    ld.s r19, 0(r20)
#include "pack.inc"
    st.g 0(r2), r16
    addi r2, r2, 32
    addi r1, r1, 128
    addi r13, r13, -1
    setp.ne p1, r13, r0
    @p1 br.simt columns_pack, columns_end
columns_end:
    exit
