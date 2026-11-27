; clear.s — 用"随时间变化"的颜色填充整个帧缓冲(逐帧动画的最小内核)
; 常量: [0]=N(像素数) [4]=base_color(ARGB8888, 第 0 帧的颜色) [8]=stride_elems
;       [12]=frame(host 每帧改这一个字) [16]=speed(每帧色相推进量, 默认 6)
; 颜色公式(与 sw/verify/cases_builtin.h 的 clear_color 逐位一致):
;   t = frame * speed              (uint32 截断)
;   r = tri(t + base_r)   g = tri(2t + base_g)   b = tri(3t + base_b)
;   tri(x): x &= 511; 取 0..255 的三角波(x<256 时 x,否则 511-x)
;   color = (base & 0xFF000000) | r<<16 | g<<8 | b
; 三个通道速率 1:2:3、初相来自 base_color ⇒ 色相平滑流动;t==0 时
; tri(base_ch)==base_ch,所以第 0 帧恰好等于 base_color,--param 4=... 行为不变。
; 三角波没有回绕突变(加色法在通道 255 处会瞬间反转,看起来像闪一下)。
; 驱动契约: stride_elems == num_warps*8(必须严格相等!各 warp 的 idx = tid + wid*8
;   恰好覆盖 0..num_warps*8-1 且无重叠无空洞,前提就是这个步长;写成 ≥8 会漏元素)
; divu 除零会给出全 1,所以 stride_elems 不能为 0;N = 0 由下面的 T==0 判定挡住
; 帧缓冲基址 0x1000_0000
        lui   r10, 0x10000        ; fb_base(4KB 对齐 ⇒ 一条 lui 就够,§4.2)
        lui   r9,  0x2000         ; const_base = 0x0200_0000
        ld.g  r11, 0(r9)          ; N        ← 8 lane 同地址 → 合并器广播
        ld.g  r12, 4(r9)          ; base_color
        ld.g  r13, 8(r9)          ; stride_elems
        ld.g  r19, 12(r9)         ; frame
        ld.g  r20, 16(r9)         ; speed
        mul   r26, r19, r20       ; t = frame*speed(32 位截断,与 C++ uint32 一致)
        slli  r25, r26, 1         ; 2t
        add   r28, r25, r26       ; 3t
        addi  r27, r0, 255        ; alpha = base & 0xFF000000(0xFF000000 = 255<<24)
        slli  r27, r27, 24
        and   r27, r27, r12
        srli  r21, r12, 16        ; r = tri(t + base_r)
        andi  r21, r21, 0xFF
        add   r21, r21, r26
        srli  r24, r21, 8         ; bit8 = 0 ⇒ 上升沿(x&0xFF); 1 ⇒ 下降沿(~x&0xFF)
        andi  r24, r24, 1
        sub   r24, r0, r24        ; 0 或 -1(0xFFFFFFFF)
        xor   r21, r21, r24       ; 等价于条件取反低 8 位,无 selp 时的分支less写法
        andi  r21, r21, 0xFF
        slli  r21, r21, 16
        srli  r22, r12, 8         ; g = tri(t + base_g)
        andi  r22, r22, 0xFF
        add   r22, r22, r25       ; g 的相位用 2t
        srli  r24, r22, 8
        andi  r24, r24, 1
        sub   r24, r0, r24
        xor   r22, r22, r24
        andi  r22, r22, 0xFF
        slli  r22, r22, 8
        andi  r23, r12, 0xFF      ; b = tri(3t + base_b)
        add   r23, r23, r28
        srli  r24, r23, 8
        andi  r24, r24, 1
        sub   r24, r0, r24
        xor   r23, r23, r24
        andi  r23, r23, 0xFF
        or    r12, r21, r22       ; color = alpha | r | g | b
        or    r12, r12, r23
        or    r12, r12, r27
        tmov  r16, tid            ; lane id
        wmov  r15, wid            ; warp id
        slli  r15, r15, 3
        add   r16, r16, r15       ; idx = tid + wid*8(各 warp 恰好覆盖 0..num_warps*8-1,无重叠无空洞)
        slli  r14, r16, 2
        add   r14, r14, r10       ; 每 lane 地址 = fb + idx*4
        slli  r15, r13, 2         ; 字节步长 = stride_elems*4(不用 imad:乘数是常量 4,装进寄存器反而多一条)
        addi  r17, r11, -1
        add   r17, r17, r13
        divu  r17, r17, r13       ; T = ceil(N/stride_elems) —— 标量循环次数(为什么必须标量见下)
        setp.eq p3, r17, r0       ; 退化情形 T==0 必须显式挡住,否则下面的 do-while 会死循环
        ipdom done
        @p3   br.simt done, done  ; 全 lane 同一条件 ⇒ 均匀跳转,不压栈
        mov   r18, r0             ; i = 0
loop:
        setp.ltu p1, r16, r11     ; p1 = idx < N。idx 单调增 ⇒ p1 只会由真变假,每轮重算即可(不需要 andp)
        @p1   st.g 0(r14), r12    ; 尾部谓词屏蔽;8 lane 地址连续 → 1 次 32B burst
        add   r14, r14, r15
        add   r16, r16, r13
        addi  r18, r18, 1
        setp.ne p2, r18, r17
        ipdom done
        @p2   br.simt loop, done  ; 条件分支必须显式给收敛点(汇编器在此前生成 ipdom)
done:
        exit
