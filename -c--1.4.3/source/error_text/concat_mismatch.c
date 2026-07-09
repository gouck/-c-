uint32 test1;
uint6 testa;
uint6 testb;
uint6 testc;
uint6 testd;

process testWidthMismatch() {
    testa[5:0] = 6'h01;
    testb[5:0] = 6'h02;
    testc[5:0] = 6'h03;
    testd[5:0] = 6'h04;

    test1[31:0] = {
        testa[5:0], 2'b0, testb[5:0], 4'h0,
        testc[5:0], testd[5:0], 6'h3
    };
}
