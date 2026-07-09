uint4 test;

process testLiteralOverflow() {
    test[3:0] = 4'h10;
}
