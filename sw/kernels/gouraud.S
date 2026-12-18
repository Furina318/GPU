; gouraud.s — 2D 仿射变换顶点 + 颜色透传(多 warp 通用)
; 常量: [0]=in_base [4]=out_base [8]=N [12]=m00 [16]=m01
;       [20]=m10 [24]=m11 [28]=tx [32]=ty [36]=stride_bytes(=24)
; 顶点: {x,y,r,g,b,a} 6×f32 = 24B;输出同布局,写入顶点输出缓冲
; 驱动契约: N ≤ num_warps*8(本内核不做 grid-stride 循环)
        lui   r9, CONST_BASE_HI
        ; 用 warp 私有的前 32B 暂存首行常量，读完再复用为顶点区。
        tmov  r1, tid
        wmov  r2, wid
        slli  r5, r1, 2
        slli  r6, r2, 8
        add   r7, r6, r5
        add   r8, r9, r5
        ld.g  r19, 0(r8)
        st.s  0(r7), r19
        ld.s  r10, 0(r6)          ; in_base
        ld.s  r11, 4(r6)          ; out_base
        ld.s  r12, 8(r6)          ; N
        ld.s  r20, 12(r6)         ; m00
        ld.s  r21, 16(r6)         ; m01
        ld.s  r22, 20(r6)         ; m10
        ld.s  r23, 24(r6)         ; m11
        ld.s  r24, 28(r6)         ; tx
        ld.g  r25, 32(r9)         ; ty
        ld.g  r13, 36(r9)         ; stride_bytes
        slli  r3, r2, 3           ; warp 的首顶点 = wid*8
        addi  r4, r3, 7
        setp.ltu p2, r4, r12      ; 最后一个顶点也有效
        mov   r4, r0
        @p2   mov r4, r13
        addi  r15, r0, 24
        setp.eq p2, r4, r15        ; 仅完整、紧密排列的 8 个顶点走整行路径
        ipdom transform
        @!p2  br.simt field_load, transform

        ; 8 个顶点共 192B。每个 warp 独占 [wid*256, wid*256+192)，
        ; 按整行搬入，按顶点读取 x/y。warp 按序执行，无跨 warp 依赖。
        imad  r8, r3, r13, r5     ; wid*192 + tid*4
        add   r16, r8, r10
        add   r17, r8, r11
        imad  r18, r1, r13, r6    ; 此 lane 对应顶点在共享区的位置
        ld.g  r19, 0(r16)
        st.s  0(r7), r19
        ld.g  r19, 32(r16)
        st.s  32(r7), r19
        ld.g  r19, 64(r16)
        st.s  64(r7), r19
        ld.g  r19, 96(r16)
        st.s  96(r7), r19
        ld.g  r19, 128(r16)
        st.s  128(r7), r19
        ld.g  r19, 160(r16)
        st.s  160(r7), r19
        ld.s  r30, 0(r18)
        ld.s  r31, 4(r18)
        j     transform

field_load:                       ; 非标准步长或尾组，逐顶点屏蔽无效 lane
        add   r14, r3, r1
        setp.ltu p1, r14, r12
        imad  r16, r14, r13, r10
        imad  r17, r14, r13, r11
        @p1   ld.g  r30, 0(r16)
        @p1   ld.g  r31, 4(r16)

transform:
        fmul  r28, r30, r22       ; m10*x
        fma.f32 r28, r31, r23, r28 ; m11*y + m10*x
        fadd  r28, r28, r25       ; + ty → y'
        fmul  r27, r31, r21       ; m01*y
        fma.f32 r30, r30, r20, r27 ; x*m00 + m01*y → x'
        fadd  r30, r30, r24       ; + tx
        ipdom field_store
        @!p2  br.simt field_store, field_store

        ; 只改共享区内的 x/y，原样保留每个顶点的 RGBA 位模式。
        st.s  0(r18), r30
        st.s  4(r18), r28
        ld.s  r19, 0(r7)
        st.g  0(r17), r19
        ld.s  r19, 32(r7)
        st.g  32(r17), r19
        ld.s  r19, 64(r7)
        st.g  64(r17), r19
        ld.s  r19, 96(r7)
        st.g  96(r17), r19
        ld.s  r19, 128(r7)
        st.g  128(r17), r19
        ld.s  r19, 160(r7)
        st.g  160(r17), r19
        exit

field_store:
        @p1   st.g  0(r17), r30
        @p1   st.g  4(r17), r28
        @p1   ld.g  r30, 8(r16)   ; r
        @p1   st.g  8(r17), r30
        @p1   ld.g  r30, 12(r16)  ; g
        @p1   st.g  12(r17), r30
        @p1   ld.g  r30, 16(r16)  ; b
        @p1   st.g  16(r17), r30
        @p1   ld.g  r30, 20(r16)  ; a
        @p1   st.g  20(r17), r30
        exit
