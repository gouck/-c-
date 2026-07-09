uint4 test;

process testHexOverflow() {
    test[3:0] = 4'h10;
}
