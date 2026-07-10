struct TestStruct {
    uint8_t field1;
    uint16_t field2;
}

process badInHeader() {
    DsPort.aft = 1;
}

void illegal_func(void) {
    Delay(10);
}

TcamKey[31:0] = { 16'h0, 16'h1 };

illegal_func(
