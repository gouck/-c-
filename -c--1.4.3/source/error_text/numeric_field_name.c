struct NumericPI {
    uint2  stpState;
    uint12 vlanId;
    uint16 ctag;
    uint48 macSa;
    uint48 macDa;
    uint3  cos;
    uint8  12SubType;
    uint16 12HdrProtocol;
}

process numericFieldCheck() {
    tmpSubType = NumericPI.12SubType[7:0];
    tmpProto = NumericPI.12HdrProtocol[15:0];
    NumericPI.12SubType = 8'h58;
}
