#ifndef KEYWORD_HEADER_H
#define KEYWORD_HEADER_H
#include <stdint.h>

typedef struct {
    uint32_t static;
    uint32_t ok_field;
} KeywordHeader;

extern uint32_t for;

uint32_t switch(uint32_t x);

#endif