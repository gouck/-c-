/*
 * @Author: TSN-Compiler 91383@tsn.local
 * @Date: 2026-07-07 15:04:39
 * @LastEditors: TSN-Compiler 91383@tsn.local
 * @LastEditTime: 2026-07-10 15:00:00
 * @FilePath: \-c--1.4.3\source\8mSpec_0821.h
 * @Description: 8m编译器 .h 文件全语法格式示例（所有支持的语法各一份）
 */

// ====================================================================
// §1  struct 定义 — 基础字段类型
// ====================================================================

/** 最小 struct：单字段 */
struct SingleField {
    uint8 byteVal;
};

/** 带 bool 字段 */
struct WithBool {
    bool   flag;
    uint16 count;
};

/** 多种 uintN 位宽覆盖 (N=1,2,3,4,5,6,7,8,10,12,16,24,32,48,64) */
struct AllUintWidths {
    uint1  b1;
    uint2  b2;
    uint3  b3;
    uint4  b4;
    uint5  b5;
    uint6  b6;
    uint7  b7;
    uint8  b8;
    uint10 b10;
    uint12 b12;
    uint16 b16;
    uint24 b24;
    uint32 b32;
    uint48 b48;
    uint64 b64;
};

/** 字段名含数字开头（如 12SubType） */
struct DigitStartField {
    uint8  12SubType;
    uint16 12HdrProtocol;
    uint8  1qPriorEn;
};

// ====================================================================
// §2  struct 定义 — 带尾随分号 / 无分号
// ====================================================================

struct WithSemicolon {
    uint8 x;
    uint8 y;
};

struct WithoutSemicolon {
    uint8 a;
    uint8 b;
}

// ====================================================================
// §3  struct 定义 — 多行 / 单行紧凑风格
// ====================================================================

struct CompactStruct { uint8 f1; uint16 f2; bool f3; }

struct MultiLineStruct {
    uint48 macDa;
    uint48 macSa;
    uint3  vlanPrior;
    uint12 vlanId;
    uint2  vlanTagged;
    bool   isLoopDetection;
    uint4  loopTtl;
    bool   isArp;
    bool   isIpv4;
    bool   isIpv6;
    uint8  ipDscp;
    bool   isUnknownPkt;
};

// ====================================================================
// §4  enum 定义 — 自动编号（从 0 开始）
// ====================================================================

enum Color {
    COLOR_NONE,
    COLOR_RED,
    COLOR_YELLOW,
    COLOR_GREEN,
};

/** 无尾随逗号 */
enum State {
    IDLE,
    BUSY,
    DONE
};

// ====================================================================
// §5  enum 定义 — 显式赋值
// ====================================================================

enum Priority {
    PRIO_LOW    = 0,
    PRIO_MEDIUM = 5,
    PRIO_HIGH   = 10,
    PRIO_CRIT   = 15,
};

/** 混合：部分显式赋值 + 部分自动续编 */
enum MixedEnum {
    A = 1,
    B = 3,
    C,         // 4
    D = 10,
    E,         // 11
    F,         // 12
};

// ====================================================================
// §6  enum 定义 — 跳值赋值
// ====================================================================

enum CpuPktType {
    CPUPKT_NONE,
    CPUPKT_EAPOL,
    CPUPKT_ARP,
    CPUPKT_IGMP,
    CPUPKT_MLD,
    CPUPKT_BPDU,
    CPUPKT_ND,
    CPUPKT_SNMP,
    CPUPKT_MACDALKP = 8,
    CPUPKT_ROUTELKP = 9,
    CPUPKT_DHCP    = 10,
    CPUPKT_MSPR,        // 11
    CPUPKT_MMRP,        // 12
    CPUPKT_MVRP,        // 13
    CPUPKT_ERPS,        // 14
    CPUPKT_CCM,         // 15
    CPUPKT_LBR     = 16,
    CPUPKT_LBM,         // 17
    CPUPKT_LTR,         // 18
    CPUPKT_LTM,         // 19
    CPUPKT_LACP,        // 20
    CPUPKT_SFLOW,       // 21
    CPUPKT_RTCP,        // 22
    CPUPKT_EFM,         // 23
    CPUPKT_UNKNOWN_MC,  // 24
    CPUPKT_UNKNOWN_UC,  // 25
    CPUPKT_BCAST,       // 26
    CPUPKT_LLDP,        // 27
    CPUPKT_TELEMETRY = 28,
    CPUPKT_SSM      = 29,
    CPUPKT_APS      = 30,
    CPUPKT_MIRROR   = 31,
};

/** 单成员 enum */
enum Singleton {
    ONLY_ONE = 42,
};

// ====================================================================
// §7  typedef — 别名（类型别名）
// ====================================================================

typedef uint32_t my_u32;
typedef uint8    byte_t;
typedef uint16   word_t;
typedef bool     flag_t;

// ====================================================================
// §8  typedef struct — 匿名 struct（无 tag）
// ====================================================================

/** @keep: .c 文件依赖此 struct */
struct CtlAclQosLookup {
    uint3 tableId2;
};

/** typedef 匿名 struct 示例 */
typedef struct {
    uint8  tableId2;
    uint8  stpState;
    uint16 vlanId;
} DemoLookup;

typedef struct {
    uint64 macDa;
    uint64 macSa;
    uint8  vlanPrior;
    uint16 vlanId;
    uint8  vlanTagged;
    uint8  isLoopDetection;
    uint8  loopTtl;
    uint8  isArp;
    uint8  isIpv4;
    uint8  isIpv6;
    uint8  ipDscp;
    uint8  isUnknownPkt;
} DemoParserResult;

/** 带 bool 字段的 typedef struct */
typedef struct {
    bool   enable;
    uint32 counter;
    uint32 step;
    uint32 cntThrd;
} StormCtrl;

// ====================================================================
// §9  typedef struct — 带 tag（命名 struct）
// ====================================================================

/** @keep: .c 文件依赖此 struct */
struct PI {
    uint2  stpState;
    uint12 vlanId;
    uint16 ctag;
    uint48 macSa;
    uint48 macDa;
    uint3  cos;
    uint8  l2SubType;
    uint16 l2HdrProtocol;
};

/** typedef struct 带 tag 示例 */
typedef struct DemoTag {
    uint8  x;
    uint16 y;
} DemoTagged;

// ====================================================================
// §10 typedef enum — 命名 enum 的 typedef
// ====================================================================

typedef enum DemoPktColorTag {
    COLOR_NONE_T,
    COLOR_RED_T,
    COLOR_YELLOW_T,
    COLOR_GREEN_T,
} DemoPktColor;

typedef enum {
    PORT_DOWN = 0,
    PORT_UP   = 1,
} PortStatus;

// ====================================================================
// §11 全局变量声明 — 纯声明（无初始化）
// ====================================================================

uint8  gByteVar;
uint16 gShortVar;
uint32 gIntVar;
uint64 gLongVar;
bool   gFlagVar;

/** 带位宽标注的全局变量（hi:lo 范围） */
uint8  demoSrcPort[2:0];
uint16 demoPktLength[11:0];
uint8  demoPrior[2:0];
uint12 demoVlanId[11:0];
uint6  tmpAclLabel;
uint8  tmpkeyPortBmp;

/** 数组声明 */
uint8 demoPacketByte[];

// ====================================================================
// §12 全局变量声明 — 带初始化值（各种字面量格式）
// ====================================================================

// --- 十进制 ---
uint8  decVar  = 255;
uint16 decVar2 = 65535;

// --- 十六进制 0x 前缀 ---
uint8  hexByte = 0xFF;
uint16 hexWord = 0xABCD;
uint32 hexDword = 0xDEAD_BEEF;
uint48 hexMac   = 0x000A_BBCC_DDEE;

// --- 裸十六进制（无 0x 前缀，仅数字开头如 1f） ---
// 注意：裸十六进制必须以数字开头后跟 hex 字母（如 1f, 0a）
//       纯字母开头（如 FF, AB, a0）词法分析器不支持裸格式，请用 0x 前缀
uint8  bareHexDigit = 1f;

// --- Verilog 风格 N'd（十进制指定位宽） ---
uint3  nd3  = 3'd7;
uint4  nd4  = 4'd15;
uint8  nd8  = 8'd255;
uint12 nd12 = 12'd100;
uint16 nd16 = 16'd2000;

// --- Verilog 风格 N'h（十六进制指定位宽） ---
uint4  nh4  = 4'hF;
uint8  nh8  = 8'hFF;
uint16 nh16 = 16'hABCD;
uint32 nh32 = 32'hDEAD_BEEF;
uint48 nh48 = 48'h000A_BBCC_DDEE;
uint64 nh64 = 64'h0123_4567_89AB_CDEF;

// --- Verilog 风格 N'b（二进制指定位宽） ---
uint1  nb1  = 1'b1;
uint2  nb2  = 2'b11;
uint3  nb3  = 3'b101;
uint4  nb4  = 4'b1100;
uint8  nb8  = 8'b1010_0101;
uint16 nb16 = 16'b1111_0000_1010_0101;
uint32 nb32 = 32'b0000_1111_0000_1111_0000_1111_0000_1111;

// --- 带 ? (don't-care) 的二进制 ---
uint4  nb_dc4  = 4'b10??;
uint8  nb_dc8  = 8'b????_0000;

// ====================================================================
// §13 位拼接常量初始化（bit_concat 扩展启用时）
// ====================================================================

/** 大括号拼接初始化 */
uint8  concatByte = { 4'b1010, 4'b0101 };
uint16 concatWord = { 8'hAB, 8'hCD };
uint32 concatDword = { 16'hDEAD, 16'hBEEF };

/** 复杂拼接（多层） */
uint48 concatMac = {
    8'h00, 8'h0A, 8'hBB, 8'hCC, 8'hDD, 8'hEE
};

/** 跨字面量混合拼接 */
uint16 mixedConcat = { 4'b1111, 4'hF, 8'd255 };

// ====================================================================
// §14 extern 声明
// ====================================================================

extern uint32_t g_externVar;
extern uint8    g_externByte;
extern bool     g_externFlag;

// ====================================================================
// §15 函数原型声明
// ====================================================================

uint32_t hash1(uint32_t arg0);
uint32_t hash2(uint32_t arg0, uint32_t arg1);
void     noArgFunc();

/** 多参数 */
uint32_t compute(uint32_t a, uint32_t b, uint32_t c, uint32_t d);

// ====================================================================
// §16 头文件保护宏（传统 C 风格）
// ====================================================================

#ifndef _8M_SPEC_0821_H_
#define _8M_SPEC_0821_H_
#include <stdint.h>
#endif