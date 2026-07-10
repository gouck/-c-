typedef uint32_t my_u32;
typedef uint8_t byte_t;
typedef uint32 my_u32b;
typedef uint8 byte_b;

typedef struct {
    uint8 a;
    uint16 b;
} Foo;

typedef enum {
    COLOR_NONE,
    COLOR_RED,
    COLOR_YELLOW = 3,
    COLOR_GREEN,
} Color;

my_u32 g_count;
byte_t g_flag;
Foo g_foo;
Color g_color;
