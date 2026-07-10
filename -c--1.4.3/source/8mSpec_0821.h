/*
 * @Author: TSN-Compiler 91383@tsn.local
 * @Date: 2026-07-07 15:04:39
 * @LastEditors: TSN-Compiler 91383@tsn.local
 * @LastEditTime: 2026-07-10 09:59:44
 * @FilePath: \-c--1.4.3\source\8mSpec_0821.h
 * @Description: 这是默认设置,请设置`customMade`, 打开koroFileHeader查看配置 进行设置: https://github.com/OBKoro1/koro1FileHeader/wiki/%E9%85%8D%E7%BD%AE
 */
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
    uint8  12SubType;
    uint16 12HdrProtocol;
}


enum PktColor {
    COLOR_NONE,
    COLOR_RED,
    COLOR_YELLOW,
    COLOR_GREEN,
}


uint6 tmpAclLabel;
uint8 tmpkeyPortBmp;