# Markdown 解析优化记录

## 开源实现与适用性

**章节标题。** LangChain 先按指定的标题级别分节，再用 `split_documents` 拆长节，子片段继承各级标题。对实验讲义，两处同名的提交要求可以由各自的实验名称区分。项目可沿用已有的标题路径，在同级章节交界处更新路径，并让长节末尾的片段保留上级标题。[LangChain 标题分片示例](https://docs.langchain.com/oss/python/integrations/splitters/markdown_header_metadata_splitter) · [项目 Markdown 分片器](../backend/src/docqa/documents/markdown.py)

**段落和句子。** WeKnora 的递归分片器依次尝试空行、换行和中文句号，只对超长部分继续拆分。Docling 从文档元素出发，超长才拆，相邻短片段在标题、题注相同且长度允许时可以合并。对一段横跨多行的课程规定，可先找完整段落或列表项边界，超长自然段再找句末，最后才按字符上限切开。表格行和代码应使用各自的边界规则。[WeKnora 默认分隔符](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L102-L109) · [WeKnora 递归拆分](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L201-L254) · [Docling 混合分片](https://docling-project.github.io/docling/concepts/chunking/#hybrid-chunker)

**表格与代码。** Docling 可以为长表的后续片段重复表头。它的按行分片器尽量保留整行，单行本身超限时才拆行。LangChain 的实验性 Markdown 分片器单独提取围栏代码块，并把围栏声明的语言写入元数据。校园资料中的考核比例表适合保留完整的数据行，并让每段都可查到列名。实验指导中的长代码块可按原行拆分，把语言标记及其原文位置传给后续片段，保留代码缩进。[Docling 表头与按行分片](https://docling-project.github.io/docling/concepts/chunking/#table-chunking-with-repeated-headers) · [LangChain 代码块元数据](https://reference.langchain.com/python/langchain-text-splitters/markdown/ExperimentalMarkdownSyntaxTextSplitter)

**引用位置。** WeKnora 的 `Chunk.Content` 保存原文中两个 Unicode 字符偏移之间的内容，`EmbeddingContent()` 在向量化时才拼入标题。项目同样可以从规范化源码直接截取片段，单独记录标题、表头和代码语言的来源。假设后半张表命中了某课程的考核比例，引用应直接定位到该数据行，表头的来源仍指向表格首行；即使相同数据行出现两次，也能凭偏移区分。[WeKnora 的片段与索引文本](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L14-L47) · [项目引用定位要求](../README.md#课题要求)

## 第 2 版的导入与分片规则

- 文件部分声明 `text/markdown`、`text/plain` 或 `text/x-markdown` 时，可读取声明的字符集。新增显式 ASCII 和 Windows-1252，仍优先使用上传请求指定的编码。BOM 冲突或解码失败会报告错误。没有编码声明时沿用原策略；存在多种合法解码的文件仍需由上传者确认。
- 只在开头 16,384 个字符内识别成对分隔行包围的 YAML 映射。简单且唯一的单行字符串 `title` 可以作为章节的上级标题。每个继承的标题都能从规范化原文按偏移截取。无效 YAML 或普通水平分隔线按 Markdown 处理；复杂标题仍保留在源码中。
- 普通章节优先保留完整段落或列表项。长自然段优先在窗口后半段寻找句末。单片上限仍为 512 个 Unicode 字符。围栏代码和管道表格采用行边界，超长围栏块保留语言声明，表格每条数据独立引用。超长数据行拆分时保留首列作为上下文。标题、表头、首列上下文各保留最多 128 个字符。
- 已入库文档使用 `POST /documents/{id}/parse` 可从已保存的正文升级片段，或用 `POST /documents/{id}/reindex` 完整重建。旧片段和旧版正文继续服务历史引用。

## 本地实测

对照基线为 `e024325`。在同一本地 PostgreSQL 环境下，向临时知识库上传两份自编讲义。两份文档都有提交要求一节和器材表，但课程名、提交地点及器材不同。5 道有答案题按文件、原文摘录和覆盖目标行号的片段判断命中，另有 1 道不存在的课程编号题。每种检索模式取前 3 个片段。两轮使用同一模型、召回策略和题目。[材料讲义](../tests/fixtures/materials-guide.md) · [光学讲义](../tests/fixtures/optics-guide.md) · [固定题目](../tests/vector_queries.json)

| 检索模式 | 首条命中，第 1 版 → 第 2 版 | 前三命中，第 1 版 → 第 2 版 |
| --- | --- | --- |
| 关键词 | 2/5 → 4/5 | 2/5 → 4/5 |
| 向量 | 3/5 → 4/5 | 4/5 → 4/5 |
| 混合 | 4/5 → 5/5 | 5/5 → 5/5 |

两版的三种模式都排除了不存在的课程编号。第 2 版中，两个同名章节的问题均能通过关键词找到对应课程。单用向量仍漏掉 `OP-302 领取地点`，单用关键词仍漏掉询问测厚仪领取地点的口语问法。这组结果衡量当前样例中片段的召回与定位，未评估答案生成。

五条器材记录中，主引用恰好覆盖目标数据行的数量从 0 条增至 5 条。两份文件总片段数从 10 增至 15，建索引时需要处理更多片段。第 2 版的 15 个片段与 44 个上下文条目均可按保存的字符范围取回原文。

另外，用 CommonMark 0.31.2 的全部 652 个公开样例运行解析，逐片检查正文、上下文、行号和字符区间，并检查片段之间有无遗漏非空白字符，652 个样例均通过。这是源码定位检查，HTML 渲染一致性不在此次评测范围内。[CommonMark 官方样例](https://spec.commonmark.org/0.31.2/spec.json)

从仓库根目录执行以下命令可复跑课程题和导入回归测试。测试覆盖带编码声明的原件、首尾分隔线、长列表、长段落、转义竖线、跨片段代码、旧版升级和历史引用。

```sh
PYTHONPATH=backend/src backend/.venv/bin/python tests/evaluate_vectors.py --split markdown
PYTHONPATH=backend/src backend/.venv/bin/python -m unittest discover -s tests -p test_markdown.py -v
```


## 第 3 版的入库和嵌套表格

Markdown 上传后用 `job_id` 查看进度。任务成功时，规范化原文、片段、PostgreSQL GIN 关键词索引和 pgvector 向量一起发布，`GET /documents/{id}/index` 可核对向量覆盖和 `ready` 状态。向量构建失败会回滚待发布的版本，可用 `POST /jobs/{job_id}/retry` 重试。原件仍可下载，已有文档仍可检索上一个版本。启动工作进程前需要按 README 准备本地 BGE 模型。

借鉴 WeKnora 在文档处理阶段统一发布索引的做法，向量沿用批量编码和同库复用。分片升级时，如果同库旧版的模型和索引输入摘要相同，也能复用旧向量。测试中，正文和上下文完全相同的一段文字升级后写入了一条向量记录，模型调用为零。[WeKnora 文档处理链路](https://github.com/Tencent/WeKnora/blob/main/website-docs/02-architecture/03-document-pipeline.md) · [pgvector 检索与索引](https://github.com/pgvector/pgvector#querying)

引用块和列表里识别出的管道表格也逐行分片，沿用 Docling 按表格数据行及表头组织片段的做法。源码中的引用符、缩进和转义都保留。长的嵌套围栏代码块保留语言上下文，短的嵌套命令继续与附近说明一起分片。[Docling 表格分片](https://docling-project.github.io/docling/concepts/chunking/#table-chunking-with-repeated-headers)

用同一份机房手册、模型和检索配置对照 `30bd05d` 与第 3 版。4 道有答案题按文件、摘录和覆盖目标行判断命中。2 道负例分别询问不存在的设备编号和实际属于相邻设备的地点。

| 指标 | 第 2 版 | 第 3 版 |
| --- | ---: | ---: |
| 关键词及混合检索首条命中，各自 | 4/4 | 4/4 |
| 向量检索首条命中 | 2/4 | 2/4 |
| 关键词及混合检索对负例返回空结果，各自 | 1/2 | 2/2 |
| 两条设备记录的主引用精确到单行 | 0/2 | 2/2 |
| 上传成功后整库补建写入量 | 4 条 | 0 条 |

原有两份讲义的混合检索首条命中仍为 5/5。机房手册中，纯向量在现有相似度门槛下仍未召回两道设备编号题，两题均由混合检索中的关键词通道命中。该对照只覆盖自编样例。已有 Markdown 可调用 `POST /documents/{id}/parse` 升级，历史引用按原版本读取。

```sh
PYTHONPATH=backend/src backend/.venv/bin/python tests/evaluate_vectors.py --split markdown-nested
```
