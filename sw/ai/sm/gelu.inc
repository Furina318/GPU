    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r3, 84(r31)
    ld.g r4, 88(r31)
    ld.g r5, 68(r31)
    ld.g r6, 64(r31)
#ifdef FFN_ROWS
    ; Each warp owns a 512-float row, including the final partial tile.
    ; C, scales and A are based at the first row of this tile.
    mov r2, r24
    tmov r11, tid
    setp.eq p3, r11, r0
    slli r11, r11, 2
    ; 3 KiB per local slot leaves the last 4 KiB for the channel cache.
    andi r1, r2, 3
    slli r10, r1, 11
    slli r1, r1, 10
    add r1, r1, r10
    add r1, r1, r11
    ; GELU uses all registers. Save the row number before reusing r24.
    st.s 0(r1), r2
    ld.g r12, 4(r31)
    ld.g r7, 8(r31)
#ifdef FFN_CACHE
    lui r13, 3
    addi r14, r0, 7
    slli r14, r14, 11
#else
    ld.g r13, 16(r31)
    ld.g r14, 20(r31)
#endif
    slli r10, r2, 2
    add r7, r7, r10
    ld.g r7, 0(r7)
    slli r10, r2, 11
    add r12, r12, r10
    add r12, r12, r11
    add r13, r13, r11
    add r14, r14, r11
    addi r2, r0, 64
    mov r15, r0
#else
    wmov r14, wid
    slli r14, r14, 5
    tmov r7, tid
    slli r7, r7, 2
    add r14, r14, r7
    add r1, r1, r14
#ifdef POST_GELU
    ; v1 up, one row. 8 warps x 8 lanes x 8 iterations.
    ; Keep the lane-zero mask while reusing r7 for the activation scale.
    setp.eq p3, r7, r0
    ld.g r12, 4(r31)
    ld.g r7, 8(r31)
    ld.g r13, 16(r31)
    ld.g r10, 20(r31)
    add r12, r12, r14
    add r13, r13, r14
    add r14, r10, r14
    ld.g r7, 0(r7)
    ld.g r2, 24(r31)
    mov r15, r0
#else
    ld.g r2, 4(r31)
    ld.g r12, 8(r31)
    slli r12, r12, 3
    slli r13, r12, 2
#endif
#endif
; Constants for exp(-2*abs(z)) stay live across all groups.
    ld.g r29, 104(r31)
    ld.g r25, 92(r31)
    ld.g r16, 72(r31)
    ld.g r17, 96(r31)
    ld.g r18, 100(r31)
    ld.g r19, 108(r31)
    ld.g r20, 112(r31)
    ld.g r21, 116(r31)
    ld.g r22, 120(r31)
    ld.g r23, 124(r31)
GELU_LOOP:
#ifdef POST_GELU
    ; Same INT32 -> FP32, row scale, channel scale, bias order as post.
    ld.g r8, 0(r12)
#ifdef FFN_CACHE
    ld.s r9, 0(r13)
    ld.s r10, 0(r14)
#else
    ld.g r9, 0(r13)
    ld.g r10, 0(r14)
#endif
    i2f r8, r8
    fmul r8, r8, r7
    fmul r8, r8, r9
    fadd r8, r8, r10
#else
    ld.g r8, 0(r1)
#endif
    fmul r9, r3, r8
    fmul r9, r9, r8
    fmul r9, r9, r8
    fadd r9, r9, r8
    fmul r9, r9, r4
    setp.flt p2, r9, r0
    fadd r24, r9, r9
    @!p2 fsub r24, r0, r24
; Same operation order as exp.inc. Reuse 0.5 (r5) and 1.0 (r6).
    fmax r24, r24, r29
    fmul r27, r24, r25
    fadd r27, r27, r16
    sub r28, r27, r16
    fsub r27, r27, r16
    slli r28, r28, 23
    add r28, r28, r6
    fmul r10, r17, r27
    fmul r26, r18, r27
    fsub r24, r24, r10
    fsub r24, r24, r26
    fma.f32 r30, r19, r24, r20
    fma.f32 r30, r30, r24, r21
    fma.f32 r30, r30, r24, r22
    fma.f32 r30, r30, r24, r23
    fma.f32 r30, r30, r24, r5
    fma.f32 r30, r30, r24, r6
    fma.f32 r30, r30, r24, r6
    fmul r24, r30, r28
    fsub r10, r6, r24
    fadd r11, r6, r24
    fdiv r10, r10, r11
    @p2 fsub r10, r0, r10
    fadd r10, r6, r10
    fmul r8, r5, r8
    fmul r8, r8, r10
#ifdef POST_GELU
    slli r11, r8, 1
    srli r11, r11, 1
    fmax r15, r15, r11
#endif
#ifdef FFN_ROWS
    st.s 32(r1), r8
    addi r1, r1, 32
    addi r12, r12, 32
    addi r13, r13, 32
    addi r14, r14, 32
    addi r2, r2, -1
#else
    st.g 0(r1), r8
#ifdef POST_GELU
    addi r11, r0, -256
    sub r12, r12, r11
    sub r13, r13, r11
    sub r14, r14, r11
    sub r1, r1, r11
    addi r2, r2, -1
#else
    add r1, r1, r13
    sub r2, r2, r12
#endif
#endif
    setp.ne p1, r2, r0
    @p1 br.simt GELU_LOOP, GELU_END
GELU_END:
#ifdef FFN_ROWS
    ; Reuse quant's peak reduction and round-to-even packing. No FP32
    ; intermediate crosses SMs or goes out to DDR.
    tmov r9, tid
    slli r9, r9, 2
    wmov r21, wid
    andi r21, r21, 3
    slli r10, r21, 11
    slli r21, r21, 10
    add r21, r21, r10
    ; Preserve the producer kind across the shared packer and row restart.
#ifdef FFN_CACHE
    addi r30, r0, 3
#else
    addi r30, r0, 2
#endif
    ld.s r24, 0(r21)
    slli r10, r9, 2
    add r10, r10, r21
    addi r13, r0, 1
    slli r13, r13, 11
    add r13, r13, r10
    ld.g r2, 0(r31)
    ld.g r3, 12(r31)
    slli r11, r24, 9
    add r2, r2, r11
    add r2, r2, r9
    add r9, r9, r21
    slli r11, r24, 2
    add r3, r3, r11
    mov r8, r6
    ld.g r6, 80(r31)
    mov r7, r16
    addi r25, r0, 8
    ld.g r5, 24(r31)
    sub r5, r5, r24
    j peak_reduce
#else
#ifdef POST_GELU
    ; A warp advances its output pointer 256 bytes per group. Keep all
    ; constants and the partial peak alive until the full 2 KiB row is ready.
    ld.g r9, 0(r31)
    sub r9, r1, r9
    srli r9, r9, 11
    setp.ne p1, r9, r0
    @p1 br.simt post_gelu_peak, post_gelu_peak
    ld.g r8, 28(r31)
    ld.g r9, 32(r31)
    ld.g r10, 24(r31)
    addi r2, r0, 8
    sub r2, r2, r10
post_gelu_wait:
    ld.g r11, 0(r8)
    setp.ne p1, r11, r9
    @p1 br.simt post_gelu_wait, GELU_LOOP
    j GELU_LOOP
post_gelu_peak:
    ld.g r17, 12(r31)
    wmov r18, wid
    slli r18, r18, 2
    add r17, r17, r18
    reduce.max.f32 r15, r15, r0
    @p3 st.g 0(r17), r15
#endif
    exit
#endif
