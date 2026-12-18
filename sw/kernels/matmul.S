; 固定 32×32 FP32。A 列主序，B/C 行主序。每个 warp 负责 8 行，lane 负责列 tid+8*j。
; [0,4096) B 全 SM 共享，按行存。[4096,8192) A 每 warp 1 KiB，按 k 存 8 行。
; 常量偏移 0/4/8 是 A/B/C 基址，24 为参与搬运的 lane 数，0 兼容旧参数块。
; K 顺序仍为 24..31、16..23、8..15、0..7，搬入时异或高两位块号。
        lui   r9, CONST_BASE_HI
        tmov  r5, tid
        slli  r5, r5, 2           ; tid*4
        wmov  r6, wid
        slli  r7, r6, 5           ; wid*32
        add   r7, r7, r5          ; row*4
        slli  r6, r6, 10          ; wid*1024
        lui   r8, 1               ; B 结束 / A 起点
        add   r26, r8, r6         ; 本 warp 的 A 起点
        ; 先借 A 区的首行分发常量，再用同一 warp 的 A 数据覆盖。
        add   r9, r9, r5
        ld.g  r11, 0(r9)
        add   r9, r26, r5
        st.s  0(r9), r11
        ld.s  r1, 0(r26)
        ld.s  r2, 4(r26)
        ld.s  r27, 8(r26)
        ld.s  r4, 24(r26)
        add   r27, r27, r6
        add   r27, r27, r5        ; C 行首 + tid*4
        add   r1, r1, r7
        addi  r10, r0, 3
        slli  r10, r10, 8         ; k ^ 24 对应的共享 A 偏移
        addi  r29, r0, 1
        slli  r29, r29, 8         ; 256
        addi  r11, r0, 4
a_tile:
        xor   r12, r9, r10        ; 保持旧版 k 块顺序 24..31,16..23,8..15,0..7
        ld.g  r13, 0(r1)
        ld.g  r14, 128(r1)
        st.s  0(r12), r13
        st.s  32(r12), r14
        add   r1, r1, r29
        ld.g  r13, 0(r1)
        ld.g  r14, 128(r1)
        st.s  64(r12), r13
        st.s  96(r12), r14
        add   r1, r1, r29
        ld.g  r13, 0(r1)
        ld.g  r14, 128(r1)
        st.s  128(r12), r13
        st.s  160(r12), r14
        add   r1, r1, r29
        ld.g  r13, 0(r1)
        ld.g  r14, 128(r1)
        st.s  192(r12), r13
        st.s  224(r12), r14
        add   r1, r1, r29

        add   r9, r9, r29
        addi  r11, r11, -1
        setp.ne p1, r11, r0
        ipdom a_done
        @p1 br.simt a_tile, a_done
a_done:
        ; 每次搬 B 的一整行（128B），4 次 32B 合并访问。
        slli  r4, r4, 4           ; 128*warp 数
        setp.eq p1, r4, r0
        @p1 addi r4, r0, 128
        @!p1 mov r7, r5
        setp.ne p2, r7, r5        ; stride=0 时仅 warp0 搬 B
        ipdom b_done
        @p2 br.simt b_done, b_done
        srli  r6, r6, 3
        add   r6, r6, r5          ; wid*128 + tid*4
        slli  r10, r10, 2         ; k ^ 24 对应的共享 B 偏移
b_row:
        add   r1, r2, r6
        xor   r12, r6, r10
        ld.g  r13, 0(r1)
        st.s  0(r12), r13
        ld.g  r13, 32(r1)
        st.s  32(r12), r13
        ld.g  r13, 64(r1)
        st.s  64(r12), r13
        ld.g  r13, 96(r1)
        st.s  96(r12), r13

        add   r6, r6, r4
        setp.ltu p1, r6, r8
        ipdom b_done
        @p1 br.simt b_row, b_done
b_done:
        bar.sync
        ; 每次计算 4 行 × 4 列。r1..16 累加，r17..20 广播 A，r21..24 读连续 B。
        mov   r25, r5
        addi  r31, r0, 2
rows:
        mov   r1, r0
        mov   r2, r0
        mov   r3, r0
        mov   r4, r0
        mov   r5, r0
        mov   r6, r0
        mov   r7, r0
        mov   r8, r0
        mov   r9, r0
        mov   r10, r0
        mov   r11, r0
        mov   r12, r0
        mov   r13, r0
        mov   r14, r0
        mov   r15, r0
        mov   r16, r0
        addi  r28, r0, 8
k_loop:
        ; 一轮展开 4 个 k。每次增加一个 A 或 B 分量，立即累加已就绪的行或列。
        ; 累加器 r(1+4*i+j) 对应本组第 i 行的第 tid+8*j 列。

        ; k + 0
        ld.s  r17, 0(r26)
        ld.s  r21, 0(r25)
        fma.f32 r1, r17, r21, r1
        ld.s  r18, 4(r26)
        fma.f32 r5, r18, r21, r5
        ld.s  r22, 32(r25)
        fma.f32 r2, r17, r22, r2
        fma.f32 r6, r18, r22, r6
        ld.s  r19, 8(r26)
        fma.f32 r9, r19, r21, r9
        fma.f32 r10, r19, r22, r10
        ld.s  r23, 64(r25)
        fma.f32 r3, r17, r23, r3
        fma.f32 r7, r18, r23, r7
        fma.f32 r11, r19, r23, r11
        ld.s  r20, 12(r26)
        fma.f32 r13, r20, r21, r13
        fma.f32 r14, r20, r22, r14
        fma.f32 r15, r20, r23, r15
        ld.s  r24, 96(r25)
        fma.f32 r4, r17, r24, r4
        fma.f32 r8, r18, r24, r8
        fma.f32 r12, r19, r24, r12
        fma.f32 r16, r20, r24, r16

        ; k + 1
        ld.s  r17, 32(r26)
        ld.s  r21, 128(r25)
        fma.f32 r1, r17, r21, r1
        ld.s  r18, 36(r26)
        fma.f32 r5, r18, r21, r5
        ld.s  r22, 160(r25)
        fma.f32 r2, r17, r22, r2
        fma.f32 r6, r18, r22, r6
        ld.s  r19, 40(r26)
        fma.f32 r9, r19, r21, r9
        fma.f32 r10, r19, r22, r10
        ld.s  r23, 192(r25)
        fma.f32 r3, r17, r23, r3
        fma.f32 r7, r18, r23, r7
        fma.f32 r11, r19, r23, r11
        ld.s  r20, 44(r26)
        fma.f32 r13, r20, r21, r13
        fma.f32 r14, r20, r22, r14
        fma.f32 r15, r20, r23, r15
        ld.s  r24, 224(r25)
        fma.f32 r4, r17, r24, r4
        fma.f32 r8, r18, r24, r8
        fma.f32 r12, r19, r24, r12
        fma.f32 r16, r20, r24, r16
        add   r25, r25, r29

        ; k + 2
        ld.s  r17, 64(r26)
        ld.s  r21, 0(r25)
        fma.f32 r1, r17, r21, r1
        ld.s  r18, 68(r26)
        fma.f32 r5, r18, r21, r5
        ld.s  r22, 32(r25)
        fma.f32 r2, r17, r22, r2
        fma.f32 r6, r18, r22, r6
        ld.s  r19, 72(r26)
        fma.f32 r9, r19, r21, r9
        fma.f32 r10, r19, r22, r10
        ld.s  r23, 64(r25)
        fma.f32 r3, r17, r23, r3
        fma.f32 r7, r18, r23, r7
        fma.f32 r11, r19, r23, r11
        ld.s  r20, 76(r26)
        fma.f32 r13, r20, r21, r13
        fma.f32 r14, r20, r22, r14
        fma.f32 r15, r20, r23, r15
        ld.s  r24, 96(r25)
        fma.f32 r4, r17, r24, r4
        fma.f32 r8, r18, r24, r8
        fma.f32 r12, r19, r24, r12
        fma.f32 r16, r20, r24, r16

        ; k + 3
        ld.s  r17, 96(r26)
        ld.s  r21, 128(r25)
        fma.f32 r1, r17, r21, r1
        ld.s  r18, 100(r26)
        fma.f32 r5, r18, r21, r5
        ld.s  r22, 160(r25)
        fma.f32 r2, r17, r22, r2
        fma.f32 r6, r18, r22, r6
        ld.s  r19, 104(r26)
        fma.f32 r9, r19, r21, r9
        fma.f32 r10, r19, r22, r10
        ld.s  r23, 192(r25)
        fma.f32 r3, r17, r23, r3
        fma.f32 r7, r18, r23, r7
        fma.f32 r11, r19, r23, r11
        ld.s  r20, 108(r26)
        fma.f32 r13, r20, r21, r13
        fma.f32 r14, r20, r22, r14
        fma.f32 r15, r20, r23, r15
        ld.s  r24, 224(r25)
        fma.f32 r4, r17, r24, r4
        fma.f32 r8, r18, r24, r8
        fma.f32 r12, r19, r24, r12
        fma.f32 r16, r20, r24, r16
        add   r25, r25, r29
        addi  r26, r26, 128
        addi  r28, r28, -1
        setp.ne p1, r28, r0
        ipdom k_done
        @p1 br.simt k_loop, k_done
k_done:
        ; lane 连续写 C，r29 为两行的字节跨度。
        st.g  0(r27), r1
        st.g  32(r27), r2
        st.g  64(r27), r3
        st.g  96(r27), r4
        st.g  128(r27), r5
        st.g  160(r27), r6
        st.g  192(r27), r7
        st.g  224(r27), r8
        add   r27, r27, r29
        st.g  0(r27), r9
        st.g  32(r27), r10
        st.g  64(r27), r11
        st.g  96(r27), r12
        st.g  128(r27), r13
        st.g  160(r27), r14
        st.g  192(r27), r15
        st.g  224(r27), r16
        add   r27, r27, r29

        ; B 回到第一行，A 从当前 warp 的前 4 行移到后 4 行。
        lui   r30, 1
        sub   r25, r25, r30
        srli  r30, r30, 2
        sub   r26, r26, r30
        addi  r26, r26, 16
        addi  r31, r31, -1
        setp.ne p1, r31, r0
        ipdom done
        @p1 br.simt rows, done
done:
        exit
