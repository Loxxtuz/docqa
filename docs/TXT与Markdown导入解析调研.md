# TXT 与 Markdown 的导入、解析和分片

校园知识库要支持从回答跳回原文。对 TXT，首先要约定解码后的哪一份正文用于显示，以及行号和字符偏移如何计算。对 Markdown，还要决定标题、列表和表格怎样随正文保留。下面跟踪 WeKnora、RAGFlow 和 Dify 各一条实际的文件入库路径。调研日期为 2026 年 12 月 7 日，依据为固定版本源码，文末另有一个本地编码对照。

## WeKnora v0.9.1

**导入与解码。** 上传服务保存原件并提交异步处理任务。内置 Go 读取器对 TXT 和 Markdown 调用同一个 `decodeText`，将结果放进 `MarkdownContent`。这个步骤直接传递解码后的正文，TXT 无需转换成带标题的 Markdown。读取器先检查带字节顺序标记（BOM）的 UTF-16，再检查 UTF-8，之后依次尝试 GB18030、Windows-1252、Latin-1。有效 UTF-8 开头的 BOM 会保留。[原件保存和任务入队](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/application/service/knowledge_create.go#L206-L280) · [文件类型分派](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/docparser/builtin_converter.go#L55-L77) · [解码顺序](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/docparser/builtin_converter.go#L193-L228)

**决定片段边界。** 空策略沿用递归分隔，优先尝试空行、换行、中文句号，对仍然过长的部分继续拆分。单层分片器在长度和重叠均未配置时，目标为 512 个 Unicode 字符，相邻片段重叠配置为 80 个字符。显式选择 `auto` 才进入结构判断，例如标题数量和密度达到条件就尝试标题分片，识别出章节编号也可以尝试按章节拆。分片器还识别围栏代码、链接和表格行等需要保护的范围。因此，上传了 `.md` 并不能单凭扩展名推断分片策略。[分隔顺序和受保护范围](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L94-L136) · [递归分隔](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L216-L254) · [策略入口](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/strategy.go#L295-L315) · [自动判断条件](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/profiler.go#L211-L235)

**原文定位有一个条件。** 读取器没有提供来源块时，服务检查解析正文是否与原始字节直接转成的字符串完全一致。通过检查后，程序按段落创建来源块，保存 Unicode 字符范围，单独校正 UTF-8 BOM。由此可推断，含中文的 GB18030 文件即使成功转码，这条补建路径也不会得到原文位置。片段自身在分片文本中的位置仍可记录。评估引用功能时，需要分别验证转码和回到原文这两件事。[来源块的建立条件](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/application/service/knowledge_source_locators.go#L16-L56) · [段落字符范围](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/sourceloc/text.go#L5-L47) · [片段及其来源的保存](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/application/service/knowledge_process.go#L4511-L4548)

## RAGFlow v1.0.0

**TXT 解析器输出整份正文。** 在 Go 通用入库流程中，文件组件将文档 ID 和文件信息交给解析器读取原件。`TextParser` 把字节解码为 UTF-8，把 CRLF 和单独的 CR 统一为 LF，在文件元数据中记下所用编码，并产出一个文本单元。此时还没有最终检索片段。共享解码函数会去掉开头的 BOM，并对非 UTF-8 输入使用编码探测与包含 GB18030 的回退顺序。[文件入口](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/file.go#L130-L163) · [TXT 解析器](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/parser/parser/text_parser.go#L46-L73) · [编码及 BOM 处理](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/parser/charset/charset.go#L237-L314)

**TXT 分片先按标点拆，再合并。** 通用模板使用换行和若干中英文标点，目标为 512 个 token，重叠比例为 0。默认路径先拆出文本单元，再按顺序合并。追加一个完整单元可能使结果超过目标，单个本来就超长的单元也会独立保留。因此，面对没有标点的长行，512 不能作为硬上限。源码对反引号标记的自定义分隔符另有分支，会跳过这次按预算合并。[模板参数](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/pipeline/template/ingestion_pipeline_general.json#L174-L197) · [拆分和合并条件](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general.go#L1185-L1255) · [自定义分隔符判断](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/token.go#L1810-L1823)

**Markdown 有独立的结构解析。** Markdown 解析器构建语法树，遍历文档块。通用分片器据此识别标题和表格，正文之后碰到新标题可另起一段，符合条件的短标题可并入紧随其后的表格。例如，课程考核比例表可以带上表名前往检索，查看命中片段时就能判断它属于哪一项考核。[语法树和块提取](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/parser/parser/markdown_parser.go#L117-L183) · [短标题与表格合并](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general.go#L878-L912) · [标题边界](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general.go#L932-L956)

## Dify 的文件上传与段落索引

以下核对 Dify 1.9.1 的知识库文件上传、内置提取器和普通段落索引（`text_model`），源码固定到提交 `cd47a47`。从上传文件到回答引用，这条路径可以回查知识库、文档和片段。若要让学生点击引用后直接跳到原文件的某一行，本项目还需要在解析时保存原文行范围。[版本记录](https://github.com/langgenius/dify/releases/tag/1.9.1) · [索引类型](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/index_processor/constant/index_type.py#L4-L7) · [回答引用字段](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/retrieval/dataset_retrieval.py#L239-L276)

1. **文件导入。** 索引任务按 `upload_file_id` 取得上传记录，将原件下载到保留扩展名的临时文件，再按小写扩展名选择提取器。默认 `ETL_TYPE=dify`，提取器分派将 `.md`、`.markdown`、`.mdx` 交给 Markdown 提取器，TXT 走普通文本分支。部署可改用 `Unstructured`，此时段落索引的自动模式会改用另一套 Markdown 提取器，自定义模式仍用内置实现。[上传记录](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/indexing_runner.py#L336-L350) · [默认配置](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/configs/feature/__init__.py#L840-L844) · [下载与可选提取器](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/extract_processor.py#L95-L121) · [内置格式分派](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/extract_processor.py#L144-L165) · [处理模式](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/index_processor/processor/paragraph_index_processor.py#L24-L33)
2. **文本解码。** 两种内置提取器先按 Python 运行环境的默认文本编码读取整份文件。遇到 `UnicodeDecodeError` 才启动编码检测，默认取开头最多 1 MiB 的字节交给 `chardet.detect_all`，按返回顺序尝试严格解码整份文件。TXT 的候选全部失败时明确报错。Markdown 在候选全部出现解码错误时会以空字符串继续解析，空白内容随后被分片步骤过滤。两条路径都可能接受能够解码但与实际编码不符的候选。[TXT 解码与错误处理](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/text_extractor.py#L18-L48) · [编码取样与候选](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/helpers.py#L18-L48) · [Markdown 解码](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/markdown_extractor.py#L96-L121) · [过滤空片段](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/index_processor/processor/paragraph_index_processor.py#L57-L76)
3. **TXT 和 Markdown 的结构。** TXT 先生成一条包含全文的记录。Markdown 则逐行识别行首的井号加空白，以每个标题为边界，把去掉井号后的标题和本节正文放在一起。行首三个反引号会切换代码块状态，块内行首的井号不触发分节。该实现没有构建多级标题路径，也没有给列表、表格或代码块分配独立位置。提取器还会从各节正文删除匹配 `<.*?>` 的文本，代码示例中的 `<T>` 也会被删去。提取器另有移除超链接和图片的构造参数，内置上传路径均保持关闭。[TXT 提取结果](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/text_extractor.py#L24-L48) · [Markdown 参数与输出](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/markdown_extractor.py#L19-L45) · [标题、围栏和正文处理](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/extractor/markdown_extractor.py#L53-L82)
4. **分片长度与边界。** 普通段落索引逐条清洗提取记录，再在各条内部切分。超长 Markdown 小节可生成多个片段，只有小节开头带有原先拼入的标题。自动模式的目标长度为 500，重叠参数为 50。虽然配置名是 `max_tokens`，该版本实际调用 `len(text)`，单位是 Unicode 码点。自动规则依次尝试空行、中文句号等分隔方式，最终可逐字符切分，实际重叠取决于切分边界。自定义模式可以指定分隔符、长度和重叠，先按指定分隔符拆开，仅对超长部分递归切分。因此，相邻的两个短段可以完全没有重叠。[自动参数](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/models/dataset.py#L314-L322) · [逐条清洗与切分](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/index_processor/processor/paragraph_index_processor.py#L35-L76) · [分隔符选择](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/index_processor/index_processor_base.py#L72-L95) · [计量及自定义分段](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/splitter/fixed_text_splitter.py#L32-L72)
5. **回答引用。** 新片段入库时保存文档 ID、片段顺序、片段正文和索引节点标识。应用开启来源展示时，检索回调可以返回知识库 ID、文档 ID、文档名、片段 ID、得分和正文。`position` 是检索结果按得分排序后的名次，从 1 开始。开发来源另有 `segment_position`，指片段在文档内的顺序。分片器默认关闭起始索引，以上两个序号都不能用来推算原文件行号。同一节内若有两条相同规定，只有在解析时分别记录其原文位置，才能准确区分两处引用。[分片器位置选项](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/splitter/text_splitter.py#L42-L48) · [可选起点的计算方式](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/splitter/text_splitter.py#L73-L85) · [片段入库](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/docstore/dataset_docstore.py#L102-L115) · [引用、片段顺序与结果排名](https://github.com/langgenius/dify/blob/cd47a47c3b4acc4d4457b73777722602c33bc950/api/core/rag/retrieval/dataset_retrieval.py#L239-L276)

## 对校园资料的取舍

**TXT 和 Markdown 可以共用解码及原件存储。** 本仓库的上传校验已经接受 UTF-8、GB18030，以及带 BOM 的 UTF-16、UTF-32。建议复用这一约定，保留原件与摘要，并记录实际编码。用于预览和分片的正文统一换行。引用可同时保存从 1 开始的行号和从 0 开始、左闭右开的 Unicode 字符范围。这样既能显示第几行，也能区分同一长行内的两个片段。[现有格式校验](../backend/src/docqa/documents/formats.py) · [项目的引用定位要求](后端实施TODO.md)

**分片规则根据实际格式选择。** TXT 可以先按空行划分自然段，长段在句末拆分，超长无标点文本再按字符上限切开。Markdown 可以沿标题层级划分章节，把标题路径作为检索元数据，代码围栏和表格按结构处理。比如两份实验都包含提交要求一节，即使节内文字相同，也能通过实验名称和原文位置加以区分。是否需要重叠，适合用一般规定与下一段的延期例外是否能同时找回来判断。上游的字符数和 token 数不宜直接互换。

**一个可复核的定位样例。** 本次用三行自编通知，按 CRLF 换行，无末尾换行。分别编码为 UTF-8、GB18030 和带小端 BOM 的 UTF-16，通过本仓库的上传内容校验，再以已知编码解码并统一为 LF。表内的字节偏移从 0 开始。这项对照只验证编码与坐标关系，未运行上述项目的检索服务。

```text
实验二
报告须在周五前提交。
经批准可延期至下周一。
```

| 原件编码 | 第三句首字节在原件中的偏移 | 规范化正文的行号 | 规范化正文的字符范围 |
| --- | ---: | ---: | --- |
| UTF-8 | 43 | 3 | `[15, 26)` |
| GB18030 | 30 | 3 | `[15, 26)` |
| UTF-16 LE，带 BOM | 36 | 3 | `[15, 26)` |

以后验收这一功能时，可以让同一条引用分别打开这三份文件并高亮第三句，再用一行超长文本、两个章节中重复的同一句话，以及代码围栏内以 `#` 开头的一行核对边界和定位。

## TXT 编码有歧义时，如何保留正确的行号和引用

### 固定版本源码与规范

WeKnora v0.9.1 的内置 TXT 读取器只把文件字节交给 `decodeText`。它优先检查 UTF-16 BOM 和有效 UTF-8，之后尝试 GB18030，其候选列表不含 Big5。RAGFlow v1.0.0 的共享解码函数能接收明确的 Big5 声明，也会在统计探测后按 GB18030、Big5 等顺序回退。但这个版本的 TXT 解析器传入固定的 `text/plain`，这条调用路径没有传入上传者的编码声明。它只把 CRLF 和单独的 CR 改为 LF。[WeKnora TXT 入口与解码器](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/docparser/builtin_converter.go) · [RAGFlow 编码候选与声明](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/parser/charset/charset.go) · [RAGFlow TXT 解析器](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/parser/parser/text_parser.go#L46-L73)

Python 的严格解码会报告所选编码中的非法字节。多种编码都接受同一组字节时，判定原始编码还需要外部信息。Unicode 的 `UTF-16LE`、`UTF-16BE`、`UTF-32LE` 和 `UTF-32BE` 名称直接指明字节序。上传协议也有传递编码的方式，RFC 7578 §4.5 允许在单个 `text/plain` 表单部分的 `Content-Type` 中附上 `charset`，实际上传时该参数可以省略。[Python 编码与解码错误](https://docs.python.org/3.11/library/codecs.html#encodings-and-unicode) · [Unicode 对编码名称和字节序的说明](https://www.unicode.org/faq/utf_bom.html) · [RFC 7578 §4.5](https://www.rfc-editor.org/rfc/rfc7578.html#section-4.5)

Unicode 将 NEL（U+0085）列为平台换行方式之一，将 LS（U+2028）和 PS（U+2029）分别定义为行分隔符和段落分隔符。Python 的 `str.splitlines()` 识别三者，也识别换页符等其他控制字符，默认丢弃分隔符，末尾换行不会产生额外一行。RFC 5147 则提供了字符定位的参照，开头作为签名的 BOM 不计入正文，每个行结束符按一个字符计，位置是两个字符之间从零编号的边界。[Unicode 17.0 §5.8](https://www.unicode.org/versions/Unicode17.0.0/core-spec/chapter-5/) · [Python 的分行规则](https://docs.python.org/3.11/library/stdtypes.html#str.splitlines) · [RFC 5147 §2.1.2](https://www.rfc-editor.org/rfc/rfc5147.html#section-2.1.2)

### 本地样例与实测结果

以下自编样例已在 Python 3.11.9 中以默认的严格模式解码。前两例的两种结果都能按各自编码还原同一组原始字节。UTF-16LE 示例甚至没有空字节；只检查空字节会漏掉这类文件。

| 原始字节（十六进制） | 按第一种编码读取 | 按第二种编码读取 |
| --- | --- | --- |
| `bd d2 b5 7b` | Big5 得到 `課程` | GB18030 得到 `揭祘` |
| `2d 4e 48 53` | 无 BOM 的 UTF-16LE 得到 `中午` | UTF-8 得到 `-NHS` |
| `00 00 02 00` | 无 BOM 的 UTF-32LE 得到 `𠀀`（U+20000） | 无 BOM 的 UTF-32BE 得到 `Ȁ`（U+0200） |

下例用一份五行通知同时核对原件字节、正文码点和浏览器字符串位置。原件使用无 BOM 的 UTF-8，最后一行以 LF 结束。按示例统一换行后，`归档` 在第五行，正文码点范围为 `[13, 15)`，原件字节范围为 `[38, 44)`。同一段规范化正文在 JavaScript 中对应 UTF-16 码元范围 `[14, 16)`，差一个位置是因为前面的 🧪 占两个 UTF-16 码元。[ECMAScript 字符串索引单位](https://tc39.es/ecma262/multipage/ecmascript-data-types-and-values.html#sec-ecmascript-language-types-string-type)

```python
import re

for sample, first, second in (
    ("bd d2 b5 7b", "big5", "gb18030"),
    ("2d 4e 48 53", "utf-16-le", "utf-8"),
    ("00 00 02 00", "utf-32-le", "utf-32-be"),
):
    raw = bytes.fromhex(sample)
    for encoding in (first, second):
        decoded = raw.decode(encoding)
        assert decoded.encode(encoding) == raw
        print(encoding, decoded)

source = "通知\r\n🧪实验\u0085交表\u2028盖章\u2029归档\n"
text = re.sub(r"\r\n|[\r\x85\u2028\u2029]", "\n", source)
assert text.splitlines() == ["通知", "🧪实验", "交表", "盖章", "归档"]
assert text.endswith("\n") and text[13:15] == "归档"
assert source.encode("utf-8")[38:44].decode("utf-8") == "归档"
assert text.encode("utf-16-le")[14 * 2:16 * 2].decode("utf-16-le") == "归档"
```

### 对校园 TXT 导入的建议

- 保留自动解码，同时允许上传者为该文件指定 Big5、GB18030 或带 LE、BE 的 UTF-16、UTF-32。按声明严格解码，声明与 BOM 冲突或字节不合法时明确报错。无声明时保留实际采用的编码，供上传者发现误读后更正。自动回退顺序能给出默认值，无法消除表中的歧义。
- 将 CRLF 作为一个换行，把单独的 CR、NEL、LS 和 PS 各转为一个 LF，保留原有 LF、空行和末尾换行。预览和引用共用这份正文，界面行号从 1 开始，正文范围按从 0 开始的 Unicode 码点计，行正文的结束偏移落在换行符前。原件保留各分隔符，日后需要区分段落与行时可回查。
- 将引用与生成它的正文版本关联。更正编码或换行规则后，从原件重新解析并重建受影响片段和位置。浏览器若按字符串索引高亮，先把码点位置换算成 UTF-16 码元位置，可用上例的第五行验收。

### TXT 解析器第 2 版的验证结果

| 同一份原件 | 第 1 版结果 | 第 2 版结果 |
| --- | --- | --- |
| 以 Big5 保存的 `課程`，上传文件部分带 `charset=big5` | 解成 `揭祘` | 接受编码声明，保留 `課程`。已误读的文档也可以用原编号重新解析 |
| 以无 BOM 的 UTF-16LE 保存的 `中午` | 解成 `-NHS` | 上传时指定 `utf-16-le`，读出 `中午` |
| 四行之间分别使用 NEL、LS、PS | 预览显示 1 行 | 预览显示 4 行，行号和字符范围按统一后的换行计算 |

以上编码样例的改善依赖文件声明或用户指定的编码。未声明时仍按原顺序解码。接口测试还验证了指定错误编码后原件和上一次成功结果都可读取，以及使用同一上传请求编号重试时能复用结果。[TXT 解析器](../backend/src/docqa/documents/parsers/text.py) · [接口验证](../tests/test_documents.py) · [使用方法](../README.md#文档上传与访问)

## Markdown 基础版

Markdown 复用 TXT 的解码、规范化正文存储和版本机制。分片模块用 markdown-it-py 读取块类型和原始行范围，从同一份正文截取片段。标题路径与表头放在 `context` 中供关键词和向量索引使用，每个上下文条目也有原文位置。WeKnora 的分片器同样把标题上下文与可引用的正文区间分开。[WeKnora 分片定义](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L14-L47)

| 输入情况 | 基础版行为 |
| --- | --- |
| 井号标题、下划线标题、跳级标题 | 按顶层标题建立路径，同级或上级标题替换旧路径；标题本身保留在正文 |
| 代码围栏、缩进代码、引用和列表 | 保留原始语法和缩进，嵌套标题不改变文档章节。未闭合的代码围栏按 Markdown 语法延续到文末 |
| 文件头的 YAML 元数据 | 单独保留由分隔行包围的原文，不解析字段 |
| 顶层管道表格 | 保存原行，用表头作为上下文；短代码块和表格整体保留，超过 512 个字符时优先按行拆分，单行过长再按字符拆分 |
| 超长标题或表头 | 正文保留完整内容，每个重复使用的上下文条目最多取原文前 128 个字符 |
| 空白、编码和附件 | 纯空白返回 `no_text`；编码遵循 TXT 规则；图片和超链接保存源码，不抓取外部资源 |

集成测试覆盖实际上传、三种检索模式、版本切换、旧引用、用户隔离及历史原件补解析。单元测试逐段核对正文和上下文的行号、字符偏移及截取内容。[Markdown 测试](../tests/test_markdown.py)
