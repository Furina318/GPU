; Six warps. Both SMs reuse the same 128 B of shared addresses.
; SM0 (four warps) executes an extra barrier. SM1 (two warps) can retire.
        wmov r1, wid
        tmov r2, tid
        slli r3, r1, 3
        add r3, r3, r2
        slli r4, r3, 2
        andi r5, r4, 127
        st.s 0(r5), r3
        bar.sm
        xori r5, r5, 32
        ld.s r6, 0(r5)
        addi r7, r0, 4
        setp.ltu p1, r1, r7
        @!p1 br.simt store, store
        bar.sm
store:
        lui r7, -524287
        add r7, r7, r4
        st.g 0(r7), r6
        exit
