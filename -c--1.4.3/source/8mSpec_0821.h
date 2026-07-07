struct CtlAclQosLookup {
    uint3 tableId2;
}

struct PI {
    uint2  stpState;
    uint12 vlanId;
    uint16 ctag;
    uint48 macSa;
    uint48 macDa;
    uint3  cos;
    uint8  l2SubType;
    uint16 l2HdrProtocol;
}

uint6 tmpAclLabel;
uint8 tmpkeyPortBmp;