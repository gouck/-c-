# .ext 文件操作手册

适用工程：

`C:\Users\91383\Desktop\tsn\compiler`

本文根据当前代码中的 `compiler/extension_loader.py`、`compiler/pipeline.py`、`compiler/lexer/pseudoc_lexer.py` 和 `source/README.ext` 整理。

## 1. .ext 文件的作用

`.ext` 文件用于描述伪 C 语言扩展。编译器会扫描 `source/` 目录下的 `.ext` 文件，并把每个扩展解析成一个 `ExtensionDef` 对象。

当前代码中 `.ext` 主要已经做到：

- 扫描 `source/*.ext`
- 跳过 `README.ext`
- 解析扩展字段
- 支持一个 `.ext` 文件内写多个扩展块
- 在 verbose 模式下打印已加载扩展
- 用已注册的扩展关键字过滤“未知语法元素”提示

当前代码中 `.ext` 还没有完整做到：

- 自动给 `TokenType` 新增真正的 token
- 自动让 parser 识别新语句
- 自动让 codegen 按 `C模板` 生成新 C 代码
- 自动支持新操作符优先级和表达式翻译

所以现在 `.ext` 更像是“扩展声明 / 语法登记 / 后续实现入口”，不是完整可执行的语法插件系统。

## 2. 放置位置

`.ext` 文件应放在：

```text
C:\Users\91383\Desktop\tsn\compiler\source\
```

例如：

```text
source\flush.ext
source\atomic.ext
source\bit_reverse.ext
```

注意：

- `README.ext` 会被编译器跳过，只适合作为说明文件。
- 真正希望被加载的文件不要以 `README` 开头。
- 文件编码建议使用 UTF-8。

## 3. 基本格式

一个 `.ext` 文件由若干个 `key: value` 字段组成。

最小示例：

```text
类型: hardware_primitive
关键字: Flush
语法: Flush portExpr;
C模板: flush_port({port});
描述: 冲刷指定端口的输出队列
```

一个文件里可以写多个扩展定义，用单独一行 `---` 分隔：

```text
类型: hardware_primitive
关键字: Flush
语法: Flush portExpr;
C模板: flush_port({port});
描述: 冲刷指定端口的输出队列

---

类型: statement
关键字: atomic
语法: atomic { ... }
C模板: __atomic_begin(); {body} __atomic_end();
描述: 原子操作块
```

注释行以 `#` 开头：

```text
# 这是注释
类型: hardware_primitive
关键字: Flush
```

## 4. 字段说明

| 字段 | 含义 | 是否必填 |
|---|---|---|
| `名称` | 扩展显示名称，不写时默认使用文件名 | 否 |
| `类型` | 扩展类别：`hardware_primitive` / `statement` / `expression` | 建议必填 |
| `关键字` | 触发扩展的关键字 | 语句类必填 |
| `操作符` | 表达式扩展的触发符号 | 表达式类必填 |
| `优先级` | 表达式操作符的优先级 | 表达式类必填 |
| `语法` | 给人看的语法说明 | 建议填写 |
| `C模板` | 期望生成的 C 代码模板 | 建议填写 |
| `描述` | 扩展说明 | 建议填写 |

### 名称

含义：扩展显示名称。

示例：

```text
名称: FlushPort
```

如果不写，默认取 `.ext` 文件名。

### 类型

含义：扩展类别。

当前约定值：

```text
hardware_primitive
statement
expression
```

说明：

- `hardware_primitive`：硬件原语类扩展，例如 `Flush port;`
- `statement`：语句类扩展，例如 `atomic { ... }`
- `expression`：表达式或操作符类扩展，例如 `a ~> 8`

示例：

```text
类型: hardware_primitive
```

### 关键字

含义：触发扩展的关键字。

适用类型：

```text
hardware_primitive
statement
```

示例：

```text
关键字: Flush
```

当前注意事项：

- 当前 lexer 不能真正动态新增 `TokenType.FLUSH`。
- `关键字` 目前主要用于登记和过滤未知关键字提示。
- 如果源码中写 `Flush`，并且 `.ext` 中注册了 `关键字: Flush`，它可以避免被当成“未注册语法元素”报警。
- 但 parser/codegen 仍然不一定能编译这个新语法。

### 操作符

含义：表达式扩展使用的触发符号。

适用类型：

```text
expression
```

示例：

```text
操作符: ~>
```

当前注意事项：

- 当前 lexer 的操作符表是静态的。
- `.ext` 中写 `操作符: ~>` 并不会自动让 lexer 识别 `~>`。
- 要真正支持新操作符，还需要修改 lexer、parser 和 codegen。

### 优先级

含义：表达式操作符的优先级。

适用类型：

```text
expression
```

示例：

```text
优先级: 12
```

参考约定：

```text
2  = 三元表达式
3  = ||
4  = &&
5  = |
8  = ==
10 = <<
11 = +
12 = *
```

当前注意事项：

- 当前代码会解析这个字段。
- 但 parser 尚未把 `.ext` 里的优先级接入表达式解析。

### 语法

含义：给人看的语法说明。

示例：

```text
语法: Flush portExpr;
```

当前作用：

- 文档说明
- GUI 或 verbose 输出时辅助理解
- 目前不参与真正语法解析

### C模板

含义：期望生成 C 代码时使用的模板。

示例：

```text
C模板: flush_port({port});
```

常见占位符：

| 占位符 | 含义 |
|---|---|
| `{body}` | 块语句内容 |
| `{port}` | 端口表达式 |
| `{left}` | 左操作数 |
| `{right}` | 右操作数 |
| `{cond}` | 条件表达式 |
| `{expr}` | 通用表达式 |

当前注意事项：

- 当前 loader 会解析 `C模板`。
- `get_hw_primitives_from_extensions()` 会提取 `hardware_primitive` 的 `keyword -> C模板` 映射。
- 但目前没有看到 codegen 真正使用 `extra_hw_primitives` 来生成 C。

### 描述

含义：扩展说明。

示例：

```text
描述: 冲刷指定端口的输出队列
```

当前作用：

- verbose 模式下展示
- GUI 摘要展示
- 方便后续维护者理解扩展用途

## 5. 类型范例

### 5.1 hardware_primitive 示例

文件：

```text
source\flush.ext
```

内容：

```text
名称: FlushPort
类型: hardware_primitive
关键字: Flush
语法: Flush portExpr;
C模板: flush_port({port});
描述: 冲刷指定端口的输出队列
```

期望伪 C 写法：

```c
Flush piSrcPort;
```

期望 C 输出：

```c
flush_port(piSrcPort);
```

当前工程状态：

```text
只能完成扩展登记；还不能保证 parser/codegen 真正支持 Flush 语句。
```

### 5.2 statement 示例

文件：

```text
source\atomic.ext
```

内容：

```text
名称: AtomicBlock
类型: statement
关键字: atomic
语法: atomic { ... }
C模板: __atomic_begin(); {body} __atomic_end();
描述: 原子操作块，块内语句不应被中断
```

期望伪 C 写法：

```c
atomic {
    DsPort[0].lrnDisable = 1;
}
```

期望 C 输出：

```c
__atomic_begin();
DsPort[0].lrnDisable = 1;
__atomic_end();
```

当前工程状态：

```text
只能完成扩展登记；parser 尚未实现 atomic 块解析。
```

### 5.3 expression 示例

文件：

```text
source\bit_reverse.ext
```

内容：

```text
名称: BitReverse
类型: expression
操作符: ~>
优先级: 12
语法: value ~> width
C模板: reverse_bits({left}, {right})
描述: 将左操作数按右操作数指定宽度进行位反转
```

期望伪 C 写法：

```c
x = macAddr ~> 48;
```

期望 C 输出：

```c
x = reverse_bits(macAddr, 48);
```

当前工程状态：

```text
只能解析 .ext 文件内容；lexer/parser/codegen 尚未真正接入新操作符。
```

## 6. 推荐编写流程

1. 在 `source/` 下新建 `.ext` 文件。
2. 写入基本字段。
3. 如果是表达式扩展，填写 `操作符` 和 `优先级`。
4. 运行编译器。
5. 查看 verbose 输出中是否出现 `Loaded N extensions`。
6. 如果只是为了登记未知语法，确认未知语法警告是否减少。
7. 如果希望真正生成 C 代码，还需要补 parser/codegen。

## 7. 当前代码层面的真实生效链路

当前 `.ext` 加载链路：

```text
source/*.ext
    ↓
compiler/extension_loader.py
    ↓
ExtensionDef
    ↓
pipeline Phase 1.5
    ↓
loaded_extensions / extra_keywords / extra_hw_primitives
```

目前实际主要用途：

```text
未知关键字提示过滤
扩展信息展示
后续语法扩展的元数据入口
```

目前还缺少的链路：

```text
.ext keyword/operator
    ↓
lexer 动态 token
    ↓
parser 动态 AST
    ↓
codegen 套用 C模板
```

## 8. 常见问题

### Q1：为什么我写了 `.ext`，源码里还是不能直接用新语法？

因为当前 `.ext` 只完成了加载和登记，没有完整接入 parser/codegen。

例如写了：

```text
关键字: Flush
```

只能说明编译器知道有一个叫 `Flush` 的扩展；不代表它已经知道 `Flush piSrcPort;` 该如何解析成 AST，也不代表知道如何生成 C。

### Q2：`C模板` 现在有没有用？

当前会被解析和保存。

`hardware_primitive` 类型还会被提取到 `extra_hw_primitives`。

但目前没有看到 C 代码生成阶段实际使用它。

### Q3：`.ext` 文件可以写多个扩展吗？

可以，用 `---` 分隔：

```text
类型: hardware_primitive
关键字: Flush
...

---

类型: statement
关键字: atomic
...
```

### Q4：字段名必须是中文吗？

按当前 `extension_loader.py` 实现，字段名匹配的是中文 key：

```text
名称
类型
关键字
操作符
优先级
C模板
语法
描述
```

所以建议严格使用这些中文字段名。

### Q5：文件名有什么要求？

建议：

```text
flush.ext
atomic.ext
bit_reverse.ext
```

不要：

```text
README_flush.ext
```

因为当前 loader 会跳过以 `README` 开头的 `.ext` 文件。

## 9. 如果后续要让 .ext 真正可执行，建议实现顺序

### 第一步：修正加载顺序

当前 pipeline 是先 lex，再加载 `.ext`：

```text
Phase 1: Lexing
Phase 1.5: Extensions
```

如果要让 `.ext` 影响 lexer，应改成：

```text
Phase 0.5: Extensions
Phase 1: Lexing
```

### 第二步：支持动态关键字 token

当前 `TokenType` 是静态枚举，无法动态增加 `FLUSH`。

可选方案：

```text
方案 A：新增通用 EXT_KEYWORD token，value 保存关键字
方案 B：不新增 token，仍用 IDENTIFIER，但 parser 查询 extension registry
```

推荐方案 B，改动更小。

### 第三步：parser 增加扩展语句入口

当 parser 遇到一个 identifier/keyword 时，检查它是否在 `loaded_extensions` 中。

根据类型处理：

```text
hardware_primitive -> ExtPrimitiveStmt
statement          -> ExtStatementStmt
expression         -> ExtBinaryExpr
```

### 第四步：codegen 使用 C模板

把 AST 中的扩展节点替换成 `C模板`：

```text
{port}  替换为端口表达式生成结果
{body}  替换为块语句生成结果
{left}  替换为左表达式
{right} 替换为右表达式
```

### 第五步：给 .ext 加错误检查

建议检查：

```text
类型是否合法
hardware_primitive 是否有 关键字 和 C模板
statement 是否有 关键字 和 C模板
expression 是否有 操作符、优先级 和 C模板
关键字是否与内置关键字冲突
操作符是否与内置操作符冲突
```

## 10. 推荐模板

### 硬件原语模板

```text
名称: YourPrimitiveName
类型: hardware_primitive
关键字: YourKeyword
语法: YourKeyword expr;
C模板: your_c_function({expr});
描述: 这里写用途
```

### 语句模板

```text
名称: YourStatementName
类型: statement
关键字: your_keyword
语法: your_keyword { ... }
C模板: your_begin(); {body} your_end();
描述: 这里写用途
```

### 表达式模板

```text
名称: YourExpressionName
类型: expression
操作符: @@
优先级: 12
语法: left @@ right
C模板: your_func({left}, {right})
描述: 这里写用途
```
