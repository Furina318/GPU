; v1 strict decode. Four warps on SM0 produce 32 consecutive channels each.
; embed: ids, embedding, embedding scales, position, X, A, gamma, beta, scales
; residual: C, weight scales, bias, activation scales, X, A, gamma, beta, scales
embed_norm:
    addi r30, r0, 1
    j decode_begin
residual_norm:
    mov r30, r0
decode_begin:
    lui r31, CONST_BASE_HI
    ld.g r1, 0(r31)
    ld.g r2, 4(r31)
    ld.g r3, 8(r31)
    ld.g r4, 12(r31)
    ld.g r5, 16(r31)
    wmov r28, wid
    tmov r10, tid
    setp.eq p3, r10, r0
    setp.ne p2, r28, r0
    slli r11, r10, 2
    slli r21, r28, 7
    add r21, r21, r11
    add r5, r5, r21
    mov r12, r21
    addi r23, r21, 128
    setp.ne p1, r30, r0
    @p1 br.simt decode_embed, decode_norm
    add r1, r1, r21
    add r2, r2, r21
    add r3, r3, r21
    ld.g r4, 0(r4)
decode_post_group:
    ld.g r13, 0(r1)
    ld.g r14, 0(r2)
    ld.g r15, 0(r3)
    ld.g r16, 0(r5)
    i2f r13, r13
    fmul r13, r13, r4
    fmul r13, r13, r14
    fadd r13, r13, r15
    fadd r13, r13, r16
    st.g 0(r5), r13
    st.s 64(r12), r13
    addi r1, r1, 32
    addi r2, r2, 32
    addi r3, r3, 32
    addi r5, r5, 32
    addi r12, r12, 32
    setp.ne p1, r12, r23
    @p1 br.simt decode_post_group, decode_norm
    j decode_norm
decode_embed:
    ld.g r1, 0(r1)
    slli r13, r1, 7
    add r2, r2, r13
    srli r13, r21, 2
    andi r13, r13, -4
    add r2, r2, r13
    slli r1, r1, 2
    add r3, r3, r1
    ld.g r3, 0(r3)
    add r4, r4, r21
    andi r1, r10, 3
    slli r1, r1, 3
decode_embed_group:
    ld.g r13, 0(r2)
    ld.g r14, 0(r4)
    srl r13, r13, r1
    slli r13, r13, 24
    srai r13, r13, 24
    i2f r13, r13
    fmul r13, r13, r3
    fadd r13, r13, r14
    st.g 0(r5), r13
    st.s 64(r12), r13
    addi r2, r2, 8
    addi r4, r4, 32
    addi r5, r5, 32
    addi r12, r12, 32
    setp.ne p1, r12, r23
    @p1 br.simt decode_embed_group, decode_norm

decode_norm:
    ld.g r2, 20(r31)
    ld.g r3, 24(r31)
    ld.g r4, 28(r31)
    ld.g r6, 32(r31)
    ld.g r7, 76(r31)
    ld.g r8, 64(r31)
    lui r9, 0x43000
    ; Rendezvous 1: X is complete. Warp 0 computes both statistics in
    ; strict lane order. Warps 1..3 overlap affine loads with that chain.
    addi r22, r0, 128
    slli r22, r22, 2
    bar.sm
    @p2 br.simt decode_prefetch, decode_join
    ; Warp 0 keeps all sixteen vectors live until the variance pass.
    ; Fold each lane in channel order, without combining partial sums.
    mov r20, r0
    addi r26, r11, 160
    addi r26, r26, 160
    ld.s r1, -256(r26)
    ld.s r3, -224(r26)
    ld.s r4, -192(r26)
    ld.s r5, -160(r26)
    ld.s r10, -128(r26)
    ld.s r12, -96(r26)
    ld.s r13, -64(r26)
    ld.s r14, -32(r26)
    ld.s r15, 0(r26)
    ld.s r16, 32(r26)
    ld.s r17, 64(r26)
    ld.s r18, 96(r26)
    ld.s r19, 128(r26)
    ld.s r23, 160(r26)
    ld.s r24, 192(r26)
    ld.s r25, 224(r26)
    reduce.add.f32 r20, r1, r20
    reduce.add.f32 r20, r3, r20
    reduce.add.f32 r20, r4, r20
    reduce.add.f32 r20, r5, r20
    reduce.add.f32 r20, r10, r20
    reduce.add.f32 r20, r12, r20
    reduce.add.f32 r20, r13, r20
    reduce.add.f32 r20, r14, r20
    reduce.add.f32 r20, r15, r20
    reduce.add.f32 r20, r16, r20
    reduce.add.f32 r20, r17, r20
    reduce.add.f32 r20, r18, r20
    reduce.add.f32 r20, r19, r20
    reduce.add.f32 r20, r23, r20
    reduce.add.f32 r20, r24, r20
    reduce.add.f32 r20, r25, r20
    @p3 fdiv r29, r20, r9
    @p3 st.s 16(r0), r29
    shfl.idx r29, r29, r0
    mov r20, r0
    fsub r1, r1, r29
    fsub r3, r3, r29
    fsub r4, r4, r29
    fsub r5, r5, r29
    fsub r10, r10, r29
    fsub r12, r12, r29
    fsub r13, r13, r29
    fsub r14, r14, r29
    fsub r15, r15, r29
    fsub r16, r16, r29
    fsub r17, r17, r29
    fsub r18, r18, r29
    fsub r19, r19, r29
    fsub r23, r23, r29
    fsub r24, r24, r29
    fsub r25, r25, r29
    fmul r1, r1, r1
    fmul r3, r3, r3
    fmul r4, r4, r4
    fmul r5, r5, r5
    fmul r10, r10, r10
    fmul r12, r12, r12
    fmul r13, r13, r13
    fmul r14, r14, r14
    fmul r15, r15, r15
    fmul r16, r16, r16
    fmul r17, r17, r17
    fmul r18, r18, r18
    fmul r19, r19, r19
    fmul r23, r23, r23
    fmul r24, r24, r24
    fmul r25, r25, r25
    reduce.add.f32 r20, r1, r20
    reduce.add.f32 r20, r3, r20
    reduce.add.f32 r20, r4, r20
    reduce.add.f32 r20, r5, r20
    reduce.add.f32 r20, r10, r20
    reduce.add.f32 r20, r12, r20
    reduce.add.f32 r20, r13, r20
    reduce.add.f32 r20, r14, r20
    reduce.add.f32 r20, r15, r20
    reduce.add.f32 r20, r16, r20
    reduce.add.f32 r20, r17, r20
    reduce.add.f32 r20, r18, r20
    reduce.add.f32 r20, r19, r20
    reduce.add.f32 r20, r23, r20
    reduce.add.f32 r20, r24, r20
    reduce.add.f32 r20, r25, r20
    @p3 fdiv r20, r20, r9
    @p3 fadd r20, r20, r7
    @p3 fsqrt r20, r20
    @p3 fdiv r20, r8, r20
    @p3 st.s 20(r0), r20
    j decode_join

decode_prefetch:
    ; Keep our gamma/beta in registers. Workers 1 and 2 also fetch
    ; warp 0's gamma and beta into [640,768) and [768,896).
    add r1, r3, r21
    add r5, r4, r21
    ld.g r23, 0(r1)
    ld.g r24, 32(r1)
    ld.g r25, 64(r1)
    ld.g r26, 96(r1)
    ld.g r12, 0(r5)
    ld.g r13, 32(r5)
    ld.g r14, 64(r5)
    ld.g r15, 96(r5)
    addi r27, r0, 3
    setp.eq p1, r28, r27
    @p1 br.simt decode_join, decode_join
    addi r27, r0, 1
    setp.eq p1, r28, r27
    @p1 add r1, r3, r11
    @!p1 add r1, r4, r11
    add r5, r22, r21
    ld.g r16, 0(r1)
    ld.g r17, 32(r1)
    ld.g r18, 64(r1)
    ld.g r19, 96(r1)
    st.s 0(r5), r16
    st.s 32(r5), r17
    st.s 64(r5), r18
    st.s 96(r5), r19

decode_join:
    ; Consume our strip before peak scratch at [128,144) reuses X.
    ld.s r16, 64(r21)
    ld.s r17, 96(r21)
    ld.s r18, 128(r21)
    ld.s r19, 160(r21)
    bar.sm
    ld.s r29, 16(r0)
    ld.s r30, 20(r0)
    @p2 br.simt decode_affine, decode_affine
    add r5, r22, r11
    addi r5, r5, 128
    ld.s r23, 0(r5)
    ld.s r24, 32(r5)
    ld.s r25, 64(r5)
    ld.s r26, 96(r5)
    ld.s r12, 128(r5)
    ld.s r13, 160(r5)
    ld.s r14, 192(r5)
    ld.s r15, 224(r5)
decode_affine:
    fsub r16, r16, r29
    fsub r17, r17, r29
    fsub r18, r18, r29
    fsub r19, r19, r29
    fmul r16, r16, r30
    fmul r17, r17, r30
    fmul r18, r18, r30
    fmul r19, r19, r30
    fmul r16, r16, r23
    fmul r17, r17, r24
    fmul r18, r18, r25
    fmul r19, r19, r26
    fadd r16, r16, r12
    fadd r17, r17, r13
    fadd r18, r18, r14
    fadd r19, r19, r15

    ; Rendezvous 3 in the column packer publishes four maxima. Each
    ; warp computes the same scale, so no broadcast barrier is needed.
    mov r3, r6
    ld.g r6, 80(r31)
    ld.g r7, 72(r31)
    mov r24, r28
    mov r9, r11
    or r12, r24, r9
    setp.eq p2, r12, r0
    slli r11, r24, 5
    addi r21, r24, 4
    slli r21, r21, 8
    add r22, r9, r21
    xori r23, r22, 4
    xori r25, r22, 8
    xori r26, r22, 12
    j columns_local
