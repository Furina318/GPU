; 40x30 cells of 8x8 pixels. Each lane writes one column.
; PARAMS[0] = 0 draws the input grid (4 warps), 1 appends the sampled
; token (one warp). See ps/hdmi_chat.py for the shared DDR layout.
        lui r1, CONST_BASE_HI
        ld.g r2, 0(r1)
        tmov r3, tid
        slli r3, r3, 2
        li r4, 0x80380000       ; 128 glyphs x 8 column masks
        add r4, r4, r3
        li r5, 0x80383000       ; output cursor, relative to first output cell
        li r6, 0xff102a31
        li r7, 0xff80efcb
        li r8, 0xfff0f5ee
        li r9, 0xff32515a
        addi r10, r0, 40
        li r11, 8960            ; (8-1)*320*4
        setp.ne p1, r2, r0
        @p1 br.simt token, done
        wmov r12, wid
        li r13, 1200
        addi r14, r0, 4
        li r15, 0x80381000
        j cell
token:
        li r15, 0x80361000      ; ARM has just written the argmax ID
        ld.g r15, 0(r15)
        addi r16, r0, 68
        li r17, 0x80390000      ; length followed by up to 16 character codes
        imad r15, r15, r16, r17
        ld.g r13, 0(r15)
        addi r15, r15, 4
        ld.g r12, 0(r5)
        addi r14, r0, 1
cell:
        ; Input grid has a color tag in bits 8..9. Output uses mint.
        setp.ne p1, r2, r0
        @p1 br.simt output_cell, render
        slli r16, r12, 2
        add r16, r16, r15
        ld.g r17, 0(r16)
        mov r18, r12
        j render
output_cell:
        ; Clear only rows 14..27 on the first character of a new page.
        li r16, 504
        setp.ltu p1, r12, r16
        @p1 br.simt character, render
        li r16, 0x10023000
        add r16, r16, r3
        li r12, 4480
clear_page:
        st.g 0(r16), r6
        addi r16, r16, 32
        addi r12, r12, -1
        setp.ne p1, r12, r0
        @p1 br.simt clear_page, character
character:
        ld.g r17, 0(r15)
        addi r15, r15, 4
        ; 36 columns, 14 rows, two cells margin on either side.
        addi r16, r0, 36
        divu r18, r12, r16
        slli r18, r18, 2
        add r18, r18, r12
        li r16, 562
        add r18, r18, r16
render:
        srli r19, r17, 8
        andi r17, r17, 127
        slli r17, r17, 5
        add r17, r17, r4
        ld.g r17, 0(r17)
        mov r20, r7
        setp.ne p1, r19, r0
        @p1 mov r20, r8
        addi r19, r19, -2
        setp.eq p1, r19, r0
        @p1 mov r20, r9
        divu r21, r18, r10
        slli r18, r18, 5
        imad r18, r21, r11, r18
        lui r21, FB_BASE_HI
        add r18, r18, r21
        add r18, r18, r3
        addi r22, r0, 8
row:
        andi r23, r17, 1
        setp.ne p1, r23, r0
        mov r24, r6
        @p1 mov r24, r20
        st.g 0(r18), r24
        srli r17, r17, 1
        li r23, 1280
        add r18, r18, r23
        addi r22, r22, -1
        setp.ne p1, r22, r0
        @p1 br.simt row, next
next:
        add r12, r12, r14
        setp.ne p1, r2, r0
        @p1 br.simt advance, done
        setp.ltu p1, r12, r13
        @p1 br.simt cell, done
        j done
advance:
        addi r13, r13, -1
        setp.ne p1, r13, r0
        @p1 br.simt cell, done
        setp.eq p1, r3, r0
        @p1 st.g 0(r5), r12
done:
        exit
