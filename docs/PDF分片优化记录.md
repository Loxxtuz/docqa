# PDF 分片优化记录

## 开源实现调研

### 段落和跨页条款

WeKnora v0.9.1 的递归分片默认依次尝试空行、单个换行和中文句号。已经放得下的段落会保留，只有超长部分才继续尝试下一级分隔符。这个办法适合保留了自然段的输入。若 PDF 解析器给每个排版行都加上换行，单个换行本身不足以判断一句话是否结束。[默认分隔符](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L109-L115) · [递归切分](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L224-L269)

RAGFlow v1.0.0 在 PDF 使用默认分隔规则时，先判断相邻页的正文能否接起来。两段须有位置，页码连续，下一段在新页的位置较高，且两段左边缘接近。段间出现空行、下一段以列表编号开头，或上一段以句号、分号、冒号等标点收尾，均会阻止这一步拼接。拼接后仍保存两页各自的来源。对校园条款而言，冒号后跨页列举条件值得单独测试，直接照搬标点规则会漏掉这种续文。[PDF 调用入口](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general.go#L238-L266) · [续文条件](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general_pdf_continuation.go#L64-L115) · [拼接与来源位置](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general_pdf_continuation.go#L39-L59)

### 标题随正文传递

WeKnora 的 Markdown 标题策略将章节路径存入独立的 `ContextHeader`。长章节拆开后，每一片按起始位置取得当时有效的标题。写入索引时再组合文档名、章节路径和正文。缺少可用 Markdown 标题时，这一策略退回普通分片。这个设计适合区分不同实验里同名的步骤，同时保留正文在原文件中的位置。[标题策略及回退](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/heading_splitter.go#L32-L47) · [长章节的标题传递](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/heading_splitter.go#L83-L115) · [构建索引文本](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/application/service/knowledge_process.go#L872-L889)

Docling Core v2.109.0 从解析器给出的标题元素维护层级。遇到新标题时移除同级及以下的旧标题，正文片段保存当前标题路径和原文元素。混合分片先按文档元素和长度拆分，再按配置合并相邻、标题路径相同且符合 token 预算的片段。使用这一做法的前提是解析阶段已经识别标题。扫描件中误识别的短行也需要在这一步处理，否则后续片段可能继承错误标题。[标题层级与片段元数据](https://github.com/docling-project/docling-core/blob/b33fc1ff4fed61061c09c2fd84e9b6e304d363d3/docling_core/transforms/chunker/hierarchical_chunker.py#L250-L315) · [分片顺序](https://github.com/docling-project/docling-core/blob/b33fc1ff4fed61061c09c2fd84e9b6e304d363d3/docling_core/transforms/chunker/hybrid_chunker.py#L712-L722) · [相邻片段合并条件](https://github.com/docling-project/docling-core/blob/b33fc1ff4fed61061c09c2fd84e9b6e304d363d3/docling_core/transforms/chunker/hybrid_chunker.py#L463-L499)

### 表头、表题与数据行

| 实现 | 后续表格片段能取得的上下文 |
| --- | --- |
| WeKnora v0.9.1 | 按 Markdown 的列名行和分隔行识别表头。换片时，表头与下一行能一起放下、列数相符且片段里还没有表头，才会补上。复制的表头不占用新的原文位置。这一规则要求输入保留 Markdown 表格结构。[识别表头](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/header_tracker.go#L24-L37) · [补表头及其来源偏移](https://github.com/Tencent/WeKnora/blob/71c32af9273482e0dad013d0e3bea2f4d719516c/internal/infrastructure/chunker/splitter.go#L479-L514) |
| Docling Core v2.109.0 | 默认把多列表格表达为首列行名、列名和值，已关联的表题排在表格前。若改用 Markdown 表格输出，且待切片段仅含一个表格元素，长表可以重复列头。位于表头前的表题只在首片保留，后续片段可能缺少区分两张使用相同列名的表所需的表题。[默认表格格式](https://github.com/docling-project/docling-core/blob/b33fc1ff4fed61061c09c2fd84e9b6e304d363d3/docling_core/transforms/chunker/hierarchical_chunker.py#L103-L178) · [长表分片条件与表题处理](https://github.com/docling-project/docling-core/blob/b33fc1ff4fed61061c09c2fd84e9b6e304d363d3/docling_core/transforms/chunker/hybrid_chunker.py#L369-L418) |
| RAGFlow v1.0.0 | 电子表格分支按完整数据行分组，向每份子表复制表题和表头行。数据行预算单独计算，超长单行或跨行合并单元格可能使片段超过目标。PDF 通用分支可按配置收集表格上下文，从前后正文各选取句子。把电子表格做法用于 PDF，须先知道哪些行是表头、哪个表题属于这张表。[电子表格调用入口](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general.go#L1105-L1138) · [复制表题、表头与完整数据行](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/table_split.go#L90-L159) · [上下文选取](https://github.com/infiniflow/ragflow/blob/db1cd5929a7885a3074547791f5ecc4d2f891739/internal/ingestion/component/chunker/general.go#L598-L645) |

## 本项目的取舍

1. **长实验步骤保留题目。** 按章、节、实验、条、步骤维护标题层级。遇到同级标题时替换旧标题并清除其下级。每个片段的 `context` 保存标题原文和来源。例如实验一、实验二都有步骤一时，调用方可读取各自的实验名。编号与较长正文同在一行时，只继承编号。
2. **先看完整句子，再选切点。** 在同一段中把原生文字和 OCR 行按阅读顺序排列。超过 512 个 Unicode 字符时，在窗口后半段依次找句末、换行、分句和空白，找不到才按字符切。每段正文分别记录涉及的原文块及字符区间。预算按正文计算，片段间无固定重叠，超长表格行完整保存。
3. **跨页条款要有续写依据。** 在已有编号标题下，前一页以逗号、冒号等结尾，或下一页开头有明确续文提示时，可连接相邻页。缺少这些提示时，要求前一行在页面底部 20%、后一行在下一页顶部 20%，行左缘相差至多页宽的 8%，且上一句未结束。新编号标题、已识别的表题和表格会另起。空白页和不相邻的页码都会断开。阈值是本版对样例的选择。
4. **课程表的每行带上表题。** 只把同页、紧靠表格之前、符合编号或常见名称的短标题关联给各行。正文包含首行列名和当前数据行，表题的来源单独保存在 `context`。上一页以具名表格结束、下一页以独立的续表标记起头且列名逐项相同时，才继承上一页的表题。列名相同本身不能证明两张表是同一张。
5. **用旧页数据升级。** 分片版本从 1 升为 2。首次查询时用数据库中已有的页文本和块重算，重建失败会回滚。并发查询在文档行锁上重查版本。新片段 ID 随重建生成。只有页文本的历史 PDF 也能提供页内字符范围。

## 样例对照

将基础版提交 `be3602e` 和本版分片器用于同一批已解析页面。第一个样例取自仓库的五页 PDF，其余使用自编条款、实验步骤和表格，输入可见分片测试。判定上下文是否完整时只读取当前片段的正文和上下文。[五页样例](../tests/fixtures/pdf-layouts.pdf) · [场景测试](../tests/test_pdf_chunking.py) · [上传与历史数据升级测试](../tests/test_documents.py)

| 检查项 | 基础版 | 本版 |
| --- | --- | --- |
| 五页样例中，课程数据行同时包含本行信息并能读到表题 | 0/2 行，表题单独占一段 | 2/2 行，均能回到第 2 页的表题 |
| 两个实验各有同名的长步骤，正文片段同时带有自己的实验名和步骤名 | 0/4 段 | 4/4 段 |
| 长步骤的排版行中间已有完整句子，第一次切分保留句末 | 0/2 个实验 | 2/2 个实验 |
| 同栏未完条款从页底续到下一页，单个片段含义务与所需材料 | 0/1 条 | 1/1 条，两页各自保留来源 |
| 五页样例中，每个正文片段都能按来源的字符范围还原 | 0/7 段具有字符范围 | 6/6 段可还原，表题另有字符范围 |

五页样例总片段数从 9 变为 8，少的一段是已关联到两条数据行的表题。其余检查覆盖列名变化或缺少续表标记时的独立表格、跨栏和空白页、超长单行、带空格和换行的历史页、扫描文本、用户归属和并发升级。

本次测量的是片段能否独立读懂、能否定位原文。检索召回率和回答正确率需要接入索引后用问题集另测。无编号标题、表题在表下方、多行表头和合并单元格仍需更多样例。字符范围对应已解析的文字，扫描件上的矩形仍是整个 OCR 块。

从仓库根目录可重复运行这些检查。第二条命令使用临时 PostgreSQL schema。

```sh
PYTHONPATH=backend/src backend/.venv/bin/python -m unittest discover -s tests -p test_pdf_chunking.py -v
PYTHONPATH=backend/src backend/.venv/bin/python -m unittest discover -s tests -v
```
