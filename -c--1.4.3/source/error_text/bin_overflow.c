uint4 test;

process testBinOverflow() {
    test[3:0] = 4'b10000;
}
