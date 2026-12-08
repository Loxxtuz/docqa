# DOCX 文档解析调研与基础设计

本文面向校园私有文档智能问答平台的 Word（`.docx`）导入需求，调研主流开源 RAG、知识库与 Wiki 项目的 DOCX 解析实现，并结合 ECMA-376（Office Open XML / WordprocessingML）标准，给出本仓库 DOCX 基础解析模块的目录组织、数据结构与边界设计。当前阶段聚焦于无耦合的解析内核，后续再接入分片、数据库持久化、异步任务与混合检索。

## 1. 开源项目与技术文档调研

调研日期为 2026 年 12 月 8 日，重点考察知识库问答平台、文档解析引擎、Wiki 导入方案以及 OOXML 底层规范。

### 1.1 RAG 与知识库平台

| 项目 | 核心实现路径 | 解析方案 | 值得借鉴之处与局限 |
| --- | --- | --- | --- |
| WeKnora | `docreader/parser/docx2_parser.py`、`docx_parser.py` | 内置引擎采用组合链 `FirstParser(MarkitdownParser, DocxParser)`，优先用 MarkItDown 转 Markdown，失败后回退到 `python-docx`；新版本另探索 Go 进程内 `anydoc` | 组合链思路适合兜底，但转成扁平 Markdown 会丢失部分原始结构定位；早期回退路径也曾出现表格和嵌套表格漏提的问题 |
| RAGFlow | `deepdoc/parser/docx_parser.py` | 基于 `python-docx` 读取段落、样式层级和表格，直接进入通用分片链路 | 保留标题样式与表格区分，适合按结构分片；但原生 `python-docx` API 将段落和表格拆成两个列表，需遍历底层 XML 才能维持真实阅读顺序 |
| Dify | `api/core/rag/extractor/word_extractor.py` | 基于 `python-docx` 提取正文、表格和关系中的图片，将表格转换为文本或 Markdown | 在工程上暴露出三类典型问题：嵌套表格和内容控件漏提、外部图片关系导致 SSRF 风险、非标准生成器生成的包在主文档关系路径上存在差异 |
| MaxKB | 知识库文档拆分器 | 结合 `python-docx` 或 `mammoth` 将 Word 转为纯文本或语义 HTML 后分段 | 语义清洗简洁，但仅输出纯文本或 HTML 时较难保留精确的段落编号、单元格合并关系和脚注映射 |

### 1.2 专用文档解析库与 Wiki 导入工具

| 工具 | 常见使用场景 | 解析机制 | 适用结论 |
| --- | --- | --- | --- |
| Docling | `docling/backend/msword_backend.py` | 将 DOCX 解析为统一的 `DoclingDocument` 结构树，识别大纲级别、标题层级、表格网格与文本框 | 统一中间结构（先解析为结构化块，再由下游分片与渲染）非常契合本项目 PDF/TXT/Markdown 已有的分层设计 |
| Unstructured | `unstructured/partition/docx.py` | 基于 `python-docx` 并结合底层 XML 解析，输出 `Title`、`NarrativeText`、`Table`、`Header`、`Footer`，支持解析 `numbering.xml` 自动编号和 `gridSpan`/`vMerge` 表格跨行跨列 | 证明仅靠 `python-docx` 高层接口无法覆盖自动编号、合并单元格和复杂 XML 容器，最终仍需直接处理 WordprocessingML 元素 |
| Mammoth | BookStack 等 Wiki 浏览器端导入 | 读取 DOCX XML 并通过样式映射输出干净的语义 HTML | 适合富文本编辑器导入，但有意丢弃页眉页脚、文本框与复杂布局细节 |
| Pandoc | Wiki.js、XWiki 批量迁移 | 解析 DOCX 为 AST，再转出 Markdown、XWiki 语法并导出媒体文件 | 功能全面，但依赖外部命令行二进制，不适合作为本项目轻量 Python 后端的强依赖 |

### 1.3 ECMA-376 WordprocessingML 关键结构与工程风险

校园里的 `.docx` 常见于教学大纲、实验指导书、奖学金/缓考管理办法、课程表和审批表模板，经常包含以下 OOXML 特性：

1. **真实阅读顺序**：主文档 `word/document.xml` 的 `<w:body>` 下交替出现段落 `<w:p>`、表格 `<w:tbl>` 和内容控件 `<w:sdt>`，必须按子节点顺序递归遍历，不能把段落和表格分开读取。
2. **标题与样式继承**：标题级别不仅来自 `Heading 1` 或中文 Word 的 `标题 1`，还定义在段落属性 `<w:pPr>/<w:outlineLvl>` 或 `word/styles.xml` 的 `<w:basedOn>` 继承链中（其中 `outlineLvl=9` 表示正文）。
3. **自动编号**：中文教务文件大量使用自动多级编号（如 `1.1`、`（一）`、`第1条`），实际编号规则位于 `word/numbering.xml` 的 `abstractNum` 与 `num` 映射中，直接读 `<w:t>` 会丢失前缀。
4. **修订痕迹（Track Changes）**：修订模式下新增文字位于 `<w:ins>`，已删除条款位于 `<w:del>`（内含 `<w:delText>`）。校园制度问答必须采纳 `<w:ins>` 并跳过 `<w:del>`，避免已废止规定被检索出来。
5. **复杂域代码（Complex Fields）**：目录页码、交叉引用和超链接常使用 `<w:fldChar w:fldCharType="begin|separate|end"/>` 与 `<w:instrText>`。解析时应跳过指令段，仅保留 `separate` 到 `end` 之间的显示文字。
6. **表格合并与嵌套**：课程表和评分标准表常见横向合并 `<w:gridSpan>`、纵向合并 `<w:vMerge>`、表头标记 `<w:tblHeader>` 以及单元格内嵌表格。需同时输出规整的二维矩阵与单元格跨度信息。
7. **文本框与兼容性分支**：文本框文字位于 `<w:txbxContent>`，且常被 `<mc:AlternateContent>` 包裹成 `<mc:Choice>` 与 `<mc:Fallback>` 两份副本。若直接全局查找 `txbxContent` 会导致文本框内容重复提取，必须优先走 `Choice` 分支。
8. **安全与鲁棒性**：DOCX 本质是 ZIP 压缩包加 XML。必须防范 ZIP 炸弹（限制条目数、单文件和累计解压字节数）、XML 实体扩展/XXE（拒绝 `<!DOCTYPE` 与 `<!ENTITY`）、路径穿越以及外链图片/关系的 SSRF（绝不主动请求外部 URL）。此外，加密 DOCX（OLE 容器或含 `EncryptedPackage`）需要给出明确错误提示。

## 2. 技术选型与去耦合原则

综合上述调研与本仓库现状（其他开发流正并行推进 TXT、PDF、Markdown 的解析、分片、入库与检索），DOCX 基础解析模块遵循以下原则：

- **零新增外部依赖**：基于 Python 3.11 标准库 `zipfile` 与 `xml.etree.ElementTree` 直接解析 OOXML，数据模型复用项目已有的 `pydantic`。不修改 `backend/requirements.txt`，避免与其他开发流产生依赖冲突，同时获得对 `styles.xml`、`numbering.xml`、`w:ins`/`w:del`、`w:sdt`、`mc:AlternateContent`、合并单元格和安全限制的完全控制。
- **独立子包、零侵入集成**：所有解析代码集中在 `backend/src/docqa/documents/parsers/docx/`，对外通过 `__init__.py` 暴露 `parse_docx`、`ParsedDocx`、`DocxParseError` 和 `DOCX_PARSER_VERSION`，调用形态与现有的 `parsers/pdf.py`、`parsers/text.py` 保持一致。本阶段不改动 `services/`、`dao/`、`api/`、`workers/` 与其他格式解析器，后续只需在服务层按媒体类型接入即可。
- **结构化中间表示**：解析器不直接拼接不可逆的 Markdown，而是输出按阅读顺序排列的结构化块列表（段落块与表格块），并保留标题路径、列表编号、单元格跨度、脚注/尾注、页眉/页脚、图片元数据和文档属性，供后续分片模块、数据库存储与引用定位复用。

## 3. 模块结构与数据模型

```text
backend/src/docqa/documents/parsers/docx/
├── __init__.py   # 公开接口：parse_docx、ParsedDocx、DocxParseError 等
├── models.py     # Pydantic 输出模型与异常定义
├── package.py    # OOXML ZIP 安全读取、关系解析、加密检测与核心元数据提取
├── styles.py     # styles.xml 样式继承/标题级别解析与 numbering.xml 列表编号追踪
├── tables.py     # 表格网格展开、gridSpan/vMerge 合并计算、表头与嵌套表格处理
└── parser.py     # 文档主流程：正文、SDT、文本框、修订、域代码、超链接、脚注与页眉页脚
```

### 核心输出结构（`ParsedDocx`）

- `parser_version`：解析器版本号（当前为 `1`），用于后续版本化存储和重解析判断。
- `metadata`：从 `docProps/core.xml` 读取的标题、主题、作者、创建与修改时间。
- `blocks`：按文档阅读顺序排列的 `DocxParagraphBlock` 与 `DocxTableBlock` 列表。
  - 每个块包含 1 起始的 `block_index`、`section_index`、`source`（`body` / `sdt` / `textbox`）和当前祖先标题路径 `heading_path`。
  - `DocxParagraphBlock` 包含 `paragraph_index`、`text`、`style_id`、`style_name`、`heading_level`、`list_info`（编号标记、层级、是否有序）、`display_text`（带自动编号前缀的展示文本）、`hyperlinks`、`note_refs` 与 `images`。
  - `DocxTableBlock` 包含 `table_index`、`rows`（对齐列数的二维字符串矩阵）、`cells`（带 `row_index`、`col_index`、`row_span`、`col_span` 的主单元格列表）、`header_row_count`、`has_nested_tables` 与纯文本摘要 `text`。
- `headers` / `footers`：按节和类型（`default` / `first` / `even`）分离保存，不污染正文检索，必要时可供预览或审计查看。
- `footnotes` / `endnotes`：过滤 Word 内置分隔符后按编号保存，并通过 `note_refs` 与正文段落关联。
- `images`：汇总文档内嵌图像的归档路径、MIME 类型、替代文本（`alt_text`）及所在 `block_index`，为后续可选图片 OCR 预留扩展点。
- `warnings`：记录非致命异常（如缺失可选关系目标），保证局部瑕疵不阻断整份文档解析。

## 4. 本阶段范围与后续衔接

- **本阶段已完成**：DOCX 安全拆包、核心元数据、样式继承与中英文标题识别、多级自动编号、修订痕迹与复杂域处理、内容控件与文本框去重提取、合并单元格与嵌套表格解析、超链接、脚注/尾注、页眉/页脚、内嵌图片元数据提取，以及完整的自动化单元测试。
- **后续阶段再接入**：DOCX 分片规则（沿用 `heading_path` 与表格行上下文生成 `Chunk`）、`document_texts` 或统一结构化块入库、`DocumentService` / `workers` 异步任务接入、预览定位接口与混合检索评测。
