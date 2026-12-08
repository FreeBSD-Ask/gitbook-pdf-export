# 安全审计报告（2026-12-08）

- 审计对象：`gitbook-pdf-export`（`main` 分支，`fd5baa8`，工作区改动见第 2 节）
- 审计范围：按用户要求，数据库与 `*.md` 等文档类文件不作为代码审计对象；实际审计 24 个受跟踪的非 Markdown 文件（Python、HTML/CSS、JavaScript、YAML、配置、测试、字体二进制），并仅用 `SECURITY.md`、`README.md`、`AGENTS.md` 核对安全策略与代码实际行为是否一致；仓库内无数据库文件
- 审计方式：人工通读 + 边界/负向测试 + 运行时探针；**未使用 CodeQL、semgrep、Sonar、Mimosa 等既有扫描工具**
- 外部资料：OWASP SSRF 防护清单（协议白名单 → DNS 解析 → IP 校验 → 端口/重定向复核 → 连接后再校验），以及 mistune 3.4 与 WeasyPrint 70 的上游实现对照
- 证据边界：静态审计 + 本机实际运行；EPUBCheck 因 GitHub 下载被网络中断而未能在本机执行，EPUB 相关结论来自对产物的直接解包检查

## 1. 结论摘要

| 编号 | 严重度 | 发现 | 状态 |
|---|---|---|---|
| F-01 | 中 | 不可信文档的原始 HTML/`<script>`/事件属性/`javascript:`、`file:` 链接原样进入 EPUB 与 PDF | **已决策（2026-12-08）：仅保留文档披露** |
| F-02 | 低 | `CustomRenderer.image()` 绕过 mistune 的 URL 白名单与属性转义，图片标题可注入属性 | 已修复 |
| F-03 | 低 | `_redact_url()` 遇非法端口抛出 `ValueError`，日志脱敏不是全函数 | 已修复 |
| F-04 | 低 | 公式缓存命中路径不校验符号链接/普通文件/体积，写入会跟随预置链接 | 已修复 |
| F-05 | 低 | CI 校验器下载无落盘体积上限，只做事后 SHA-256 校验 | 已修复 |
| F-06 | 信息 | 任意 `src="..."`（含 `<video>`/`<audio>`/`<iframe>`）被当作图片下载并替换为占位图 | 未修复 |
| F-07 | 信息 | `fonts/` 缺少 SIL OFL 1.1 授权文本（README 已声明授权） | 未修复 |
| F-08 | 信息 | `SECURITY.md` 未披露 EPUB 脚本与 PDF `javascript:`/`file:` 链接后果 | 已更新 |

上一轮（2026-11-28）报告的 SSRF、路径收敛、TeX paranoid、输出目录保护、哈希固定与 CI 加固均复核有效，未回退。

## 2. 逐条说明

### F-01（中，未修复）原始 HTML 与危险链接透传

**位置**：`mdconv.py` `CustomRenderer`（`escape=False`）、`process_single_markdown_file()`、`generate_epub_with_ebooklib()`、`build_pdf_url_fetcher()`。

**证据**（本机探针，源码原样进入产物）：

- `EPUB/chap_1.xhtml` 保留 `<script>alert('epub-xss')</script>` 与内联 `<svg><script>…</script></svg>`；
- `EPUB/chap_1.xhtml` 保留 `<a href="javascript:alert(1)">`；
- 不可信文档的 `<style>`（含 `@import url(https://…)`）原样进入 EPUB 章节；`strip_epub_css()` 只处理 `start.html` 的样式，不处理章节内样式；
- PDF 的 `/Link` 注解出现 `/URI javascript:alert(1)` 与 `/URI file:///C:/Windows/win.ini`（WeasyPrint 不为链接 URI 做协议过滤）。

**影响**：脚本化 EPUB 阅读器中的存储型 XSS；PDF 阅读器点击 `javascript:` URI 可能执行脚本（取决于阅读器）、点击 `file:` URI 可能打开本地文件。这是 `escape=False`（GitBook 兼容）的直接后果，上一轮已列为残余风险，但未披露 EPUB/PDF 链接层面的具体后果，也没有开关。

**建议（三选一，需产品决策）**：

1. 维持现状，仅更新文档（本次已补 `SECURITY.md`）——适合只处理可信文档的用法；
2. 新增 `--sanitize-html` 白名单开关（推荐用于不可信文档）：剥离 `script`、`on*` 事件属性、`javascript:`/`file:` URI、章节内 `<style>`，默认关闭以保持兼容；
3. 默认启用白名单——最安全，但会改变现有 GitBook 文档的渲染结果。

**决策记录（2026-12-08）**：用户选择“仅保留文档披露”。代码不做标签级过滤；`SECURITY.md` 已补充原始 HTML/脚本/危险链接后果与公式缓存信任边界说明，残余风险见第 4 节第 3 条。后续如需清洗能力，按方案 2 单独实现并配回归测试。

### F-02（低，已修复）图片属性注入

**位置**：`mdconv.py:1077` `CustomRenderer.image()`。

**原因**：覆盖上游 `HTMLRenderer.image()` 时直接拼接 `src="{url}"`、`alt="{text}"`、`title="{title}"`，绕过了 mistune 3.4 的 `sanitize_url()`（协议白名单，`javascript:`/`file:` → `#harmful-link`）与 `escape_attribute()`。

**证据**：`![注入](a.png "t\" onerror=\"alert(1)")` 生成 `<img … title="t" onerror="alert(1)"/>`（修复前）；修复后 EPUB 中为 `title="t&quot; onerror=&quot;alert(1)"`，`onerror` 只是属性值文本。

**处置**：`src` 改走 `self.sanitize_url()`，`alt`/`title` 改用 `self.escape_attribute()`（`alt` 先 `striptags()`），图注取纯文本（不保留内联强调）；`process_src_match()` 对 `#` 锚点/占位引用跳过本地化，避免把 `#harmful-link` 误当文件复制。

### F-03（低，已修复）日志脱敏函数遇非法端口抛出

**位置**：`mdconv.py:354` `_redact_url()`。

**原因**：`urlparse()` 本身成功，但 `parsed.port` 对 `:99999`、`:abc` 抛 `ValueError`，该访问不在 try 内。

**证据**：`_redact_url('http://example.com:99999/a.png')` 抛 `ValueError`；`validate_remote_image_url()` 返回 `None` 后，`download_remote_image()` 的错误分支调用 `_redact_url()` 再次抛出，被宽泛的 `except` 吞掉后消息退化为 `Download failed <invalid-url>: Port out of range`；PDF fetcher 中该异常把预期的 `URLFetchingError` 变成 WeasyPrint 仅记录并跳过的 `ValueError`。

**处置**：端口访问单独 try，失败时退化为不带端口的形式；`urlparse` 的异常捕获扩展为 `(ValueError, TypeError)`。回归测试覆盖两种非法端口。

### F-04（低，已修复）公式缓存命中/写入的链接与体积校验

**位置**：`mdconv.py` 的 `ensure_formula_svg()` / `_read_cached_svg()` / `_write_cached_svg()` / `_open_write()` / `_read_bytes()`（行号随重构变化，以符号名为准）。

**原因**：命中持久缓存时直接读取 `cached_path`，未判断是否为普通文件/符号链接/超限；写回缓存用 `shutil.copy()`，目标若是预置符号链接会**跟随链接写穿**（Windows 上无法用 `O_NOFOLLOW` 阻止，实测确认）。`MDCONV_FORMULA_CACHE` 可指向共享目录，属于本地信任边界。

**处置**（最终实现）：

- 读取（`_read_cached_svg()`）：先拒绝符号链接并用 `realpath` 复核路径，打开时叠加 `O_NOFOLLOW`（POSIX）与 `O_NONBLOCK`（FIFO 不阻塞），再用 `fstat` 复核普通文件，读取长度限制为 `REMOTE_IMAGE_MAX_BYTES + 1` 字节；
- 写入（`_write_cached_svg()`）：`tempfile.mkstemp()` 创建唯一临时文件（`O_EXCL`，不会打开预置的符号链接/FIFO），1 MiB 分块流式复制并限制 20 MiB，最后 `os.replace()` 原子替换；临时文件在异常路径清理；
- 缓存条目加格式版本前缀 `v2_`，新旧版本进程不会交叉读到对方写了一半的条目；
- 缓存命中写 `images_dir` 时用 `_write_bytes_atomic()`（临时文件 + 原子替换），并发读者不会拿到截断图片；
- `_read_bytes()` 使用 `O_NOFOLLOW`；`_open_write()` 改为同目录 `tempfile.mkstemp()` 临时文件 + `os.replace` 原子替换（POSIX/Windows 都只替换目录项，不写穿预置符号链接）；
- 回归测试验证“不读链接目标、不写穿链接、FIFO 不阻塞、超限条目被忽略且内存受限”。

### F-05（低，已修复）CI 校验器下载体积

**位置**：`tests/verifier_common.py:101` `download_fixed_host()`。

**原因**：`shutil.copyfileobj()` 无上限，`MAX_VERIFY_BYTES`（128 MiB）只在下载完成后的 `sha256_file()` 生效。主机固定为 HTTPS 且 SHA-256 固定，风险低，但异常上游可在校验前写满磁盘。

**处置**：边下边计数，超过上限立即中止；删除不再使用的 `shutil` 导入。

### F-06（信息，未修复）非图片 `src` 被当作图片下载

**位置**：`mdconv.py:947` `process_src_match()`（`src="..."` 正则对任意标签生效）。

**证据**：`<video src="https://example.com/v.mp4">` 触发一次图片下载尝试（404），随后被替换为 1×1 占位图。

**影响**：抓取策略仍然生效，不构成安全边界突破；属于语义错误与多余网络请求。建议只处理 `<img>`/`<picture>`/`<source>` 等标签，或先按标签名过滤。

### F-07（信息，未修复）字体授权文本

`fonts/LXGWWenKaiGBScreen.ttf`、`fonts/LXGWWenKaiMonoGBScreen.ttf` 为霞鹜文楷 GB 屏幕版（SIL OFL 1.1）。README 已声明授权，但仓库未附 `OFL.txt`；OFL 再分发要求随附授权文本。属许可证合规问题，不影响代码安全。

### F-08（信息，已更新）安全文档

`SECURITY.md` 已补充两条：不可信文档的原始 HTML/脚本/危险链接后果与 `--no-remote-images` 建议；公式缓存目录的本地信任边界说明。

## 2.1 Sourcery 评审复核（PR #51）

Sourcery 在 PR #51 报告 6 条（5 条标记为阻塞性），逐条复核如下：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| S-01 | 高 | `sanitize_url()` 不转义引号，URL 可闭合 `src` 注入属性 | 契约问题成立；当前 mistune 3.4 会把目标中的引号百分号编码，解析层暂不可达，但渲染器不应依赖上游这一行为 | `src` 也走 `escape_attribute()`，新增回归测试 |
| S-02 | 中 | 无读端 FIFO 缓存条目会让 `_write_bytes()` 阻塞，导出挂起 | 成立（写回路径会打开缓存目标） | 改为临时文件 + `os.replace` 原子替换；读取用 `O_NONBLOCK` + `fstat`，Windows 额外 `islink` 检查；新增 FIFO 测试 |
| S-03 | 中 | 并行构建可能读到/留下不完整缓存 | 成立 | 同一原子替换修复：读者只会看到旧的或新的完整条目；临时文件按 PID 唯一并在异常时清理 |
| S-04 | 中 | 巨大 SVG 在写缓存前被整体读入内存 | 成立 | `_write_cached_svg()` 按 1 MiB 分块流式复制，超过 20 MiB 立即中止 |
| S-05 | 低 | alt 中的 HTML 实体会被双重编码 | **误报**：`escape_attribute()` 的实现是 `escape(unescape(s))`，已验证 `A &amp; B` 保持单次编码 | 不改实现，新增回归测试锁定行为 |
| S-06 | 中 | 下载失败会在缓存目录残留半成品 | 成立 | `download_fixed_host()` 在超限/写入失败时删除半成品；用假连接新增回归测试 |

修复后本机全量测试：**103 tests OK**（5 项平台跳过）。

第三轮 `@sourcery-ai review` 报告 4 条（2 中、2 低），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| T-01 | 低 | 源文件打开失败时临时文件描述符泄漏，Windows 上无法删除 | 成立 | 先打开源文件再创建临时文件，`with` 管理源句柄 |
| T-02 | 中 | 超大缓存测试只有 70 字节，无法发现“整体读入后拒绝” | 成立 | 改为 64 MiB 稀疏文件 + `tracemalloc`，断言峰值 < 8 MiB |
| T-03 | 中 | 下载测试未断言清理前的写入是否超限 | 成立 | 用写入探针记录每次 `tell()`，断言不超过上限 |
| T-04 | 低 | 报告测试数矛盾（102/103），F-04 描述与最终实现不一致 | 成立 | 统一为 103，并按临时文件 + 原子替换的最终实现重写 F-04 |

最终本机全量测试：**103 tests OK**（5 项平台跳过）。

第四轮 `@sourcery-ai review` 报告 1 条（中），处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| R-01 | 中 | 在 Windows 上，`_open_write()` 会跟随预置符号链接并截断其目标 | 成立（`O_NOFOLLOW` 在 Windows 上为 0） | 打开前显式 `islink` 检查并失败；POSIX 保留 `O_NOFOLLOW` 兜底；新增回归测试 |

修复后本机全量测试：**104 tests OK**（5 项平台跳过）。

第五轮 `@sourcery-ai review` 报告 4 条（2 中），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| U-01 | 中 | Windows 上 `islink` 检查与 `os.open` 之间可被换成符号链接，`O_TRUNC` 写穿目标 | 成立（纯 Python 在 Windows 无原子 no-follow open） | `_open_write` 改为同目录临时文件 + `os.replace`：POSIX/Windows 上都只替换目录项，不写穿链接 |
| U-02 | 低 | 缓存父目录为符号链接时 `realpath` 复核放行目标目录内的普通文件 | 设计如此：缓存目录本身允许是操作者配置的符号链接；只保证条目不指向目录外 | 注释与实现说明对齐，明确只拒绝条目符号链接 |
| U-03 | 中 | 强杀进程会遗留 `.mdconv-cache-*.tmp`，反复中断累积占满缓存卷 | 成立 | 新增 `_cleanup_stale_cache_temps()`，按修改时间清理超过 1 小时的临时文件，每进程每目录一次 |
| U-04 | 中 | tracemalloc 测试在运行时已开启时失败/误关跟踪器 | 成立 | 保留原跟踪状态、测量前 `reset_peak()`，仅自启时 `stop()` |

修复后本机全量测试：**105 tests OK**（5 项平台跳过）。

第六轮 `@sourcery-ai review` 报告 5 条（3 中、2 低），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| V-01 | 中 | 下载失败会删除调用方原有目标文件 | 成立（失败发生在打开前也会 `os.remove`） | 记录本次是否真正创建/截断目标，仅在是时删除 |
| V-02 | 低 | 清理可能删除仍在写入的缓存临时文件 | 成立（并发清理 vs 活动写入） | 清理移到 `main()` 主进程、启动 worker 之前，消除并发窗口；年龄阈值保留 |
| V-03 | 中 | tracemalloc 已启用且已有 ≥8 MiB 存活分配时绝对峰值断言失败 | 成立 | 改为断言峰值增量（`peak - current`） |
| V-04 | 中 | 清理测试未验证活动写入被保留 | 成立 | 增加近期临时文件，断言清理后仍存在 |
| V-05 | 低 | 报告称 `_open_write()` 使用 `O_NOFOLLOW`，与最终实现不符 | 成立 | F-04 条目改为临时文件 + `os.replace`，`O_NOFOLLOW` 仅用于读取 |

最终本机全量测试：**105 tests OK**（5 项平台跳过）。

第七轮 `@sourcery-ai review` 报告 4 条（1 中、3 低），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| W-01 | 中 | 同一公式并发渲染会争抢相同的临时输出路径 | 成立（渲染临时路径原为 `路径.tmp<pid>`） | LaTeX/MathJax 渲染均改用 `tempfile.mkstemp()` 唯一临时文件，再 `os.replace` 发布 |
| W-02 | 低 | 清理可能删除另一个进程仍在写入、但 mtime 超过 1 小时的临时文件 | 理论上成立；渲染子进程有 120 s/60 s 超时，mtime 超 1 小时只可能是进程被挂起 | 已把清理限制在 `main()` 启动 worker 之前；极端挂起场景作为残余记录 |
| W-03 | 低 | 进程内只清理一次，后续 `main()` 不再清理新遗留文件 | 成立 | 移除 `_STALE_CACHE_CLEANED` 状态，每次 `main()` 都扫描 |
| W-04 | 低 | 报告 F-04 的行号引用已过期 | 成立 | 改为符号名引用，不再依赖行号 |

最终本机全量测试：**105 tests OK**（5 项平台跳过）。

第二轮 `@sourcery-ai review` 又报告 10 条（1 高、8 中、1 中于测试），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| S-07 | 中 | 可预测的临时路径可被预置符号链接/FIFO | 成立（`_write_cached_svg` 的 `.tmp<pid>`） | 改用 `tempfile.mkstemp()`（O_EXCL 唯一文件）+ `os.replace` |
| S-08 | 高 | `<figcaption>` 保留 alt 中的可执行标记 | 成立；虽然正文本来允许原始 HTML，但图注应只当文本 | 图注改用 `escape_attribute(striptags(text))`，新增回归测试 |
| S-09 | 中 | Windows 上 islink 检查与 open 之间有替换窗口 | 平台限制：纯 Python 在 Windows 没有原子的 no-follow open；已加 realpath 复核 | 缩小窗口并在代码/报告记录残余；POSIX 仍由 `O_NOFOLLOW` 原子拒绝 |
| S-10 | 中 | fstat 后文件增大可绕过 20 MiB 限制 | 成立（无界 `f.read()`） | 改为 `f.read(MAX+1)` 并拒绝超限 |
| S-11 | 中 | 同 PID 并发写入共用临时路径 | 成立 | `mkstemp()` 每次调用生成唯一路径 |
| S-12 | 中 | 新旧版本进程共用缓存可能读到半成品 | 成立（旧版原地写） | 缓存条目加格式版本前缀 `v2_`，与旧版路径隔离 |
| S-13 | 中 | 缓存命中复制被中断会留下截断图片 | 成立（共享 `images_dir`） | 新增 `_write_bytes_atomic()`：临时文件 + 原子替换 |
| S-14 | 中 | 超大缓存测试允许截断数据通过 | 成立（测试太弱） | 断言输出与完整渲染结果逐字节相等 |
| S-15 | 中 | FIFO 测试可能放过符号链接 | 成立（`os.stat` 跟随链接） | 改用 `os.lstat` + `S_ISREG` + `islink` 断言 |
| S-16 | 中 | 不完整缓存写入可绕过子串断言 | 成立 | 断言缓存字节与渲染结果完全一致 |

修复后本机全量测试：**103 tests OK**（5 项平台跳过）。

第八轮 `@sourcery-ai review` 报告 4 条（1 中、3 低），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| X-01 | 中 | dvisvgm 失败但 `mkstemp` 已建空文件，发布空结果 | 成立（预创建文件使存在性检查失效） | 三处渲染（LaTeX xelatex/latex、MathJax）增加 `returncode` 与 `getsize>0` 校验 |
| X-02 | 低 | 超限响应按 OSError 处理导致重试 3 次、约 384 MiB 浪费 | 成立 | 新增 `DownloadTooLarge` 异常，调用方不重试 |
| X-03 | 低 | 清理可能删除另一进程仍在写入的临时文件 | 成立 | 新增跨进程 `_cache_lock`，清理与写入互斥，超时跳过 |
| X-04 | 低 | 报告称图注保留内联强调 | 成立（现为纯文本） | 报告 F-02 改为“图注取纯文本” |

最终本机全量测试：**105 tests OK**（5 项平台跳过）。

第九轮 `@sourcery-ai review` 报告 1 条（中），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| Y-01 | 中 | 过期锁（mtime > 10 分钟）会被误删，导致清理与活动写入重叠 | 成立（基于 mtime 的过期锁不可靠） | `_cache_lock` 改用 OS 级文件锁（POSIX `flock` / Windows `msvcrt.locking`），进程退出由内核释放，不再做过期锁删除 |

最终本机全量测试：**105 tests OK**（5 项平台跳过）。

第十轮 `@sourcery-ai review` 报告 3 条（2 中、1 低），复核与处置：

| # | 严重度 | 评论 | 复核结论 | 处置 |
|---|---|---|---|---|
| Z-01 | 低 | 缓存锁文件被预置符号链接时 `os.open(O_CREAT)` 会跟随并创建目录外文件 | 成立 | 打开前 `islink` 拒绝 + `O_NOFOLLOW`（POSIX） |
| Z-02 | 中 | 注入事件处理器的测试只查子串 ` onerror="`，未加引号变体可绕过 | 成立 | 改用 BeautifulSoup 解析 `<img>`，断言无 `onerror` 属性 |
| Z-03 | 中 | 公式测试只检查文件名，零字节 SVG 也能通过 | 成立 | 新增 `assert_formula_svgs`，断言文件非空且按头识别为 `image/svg+xml` |

另修复一个本机环境缺陷：dvisvgm 在 cwd 位于非 C: 盘时报 Windows error 87，已把 cwd 设为输出目录。

最终本机全量测试：**105 tests OK**（5 项平台跳过）。

## 3. 复核为设计内或已覆盖的边界

- **SSRF**：仅 `http/https`；`getaddrinfo` 全部结果必须 `is_global`（IPv4-mapped IPv6、`169.254.169.254`、`100.64.0.0/10` 均被拒，实测）；逐跳重定向复检；20 MiB 上限；响应必须通过图片头嗅探；连接后复核实际对端 IP（配置代理时跳过）；`--no-remote-images` 同时约束 PDF fetcher；PDF fetcher 的 `file:` 仅限 `fonts/`、`highlight.css` 与构建目录，`allow_redirects=False`。DNS rebinding 的“解析—连接”窗口仍存在，属已知残余。
- **路径收敛**：`resolve_within()` / `resolve_image_within()` / `local_image_path()` 对 `..`、绝对路径、跨盘符、Windows ADS 形式、符号链接均拒绝（实测 `D:evil.txt`、`C:\Windows\win.ini`、`foo:bar.png` 边界）。
- **TeX**：`cwd=临时目录` + 相对 `formula.tex`；`openin_any=p` / `openout_any=p`（POSIX 只认小写变量，已处理）；未启用 `shell-escape`；120 秒超时。MiKTeX 可能忽略 kpathsea 变量，仍是残余。
- **输出目录**：`_check_output_dir()` 拒绝文件系统根、主目录及其父目录、当前目录及其父目录、与 `docdir` 双向重叠；`main()` 与 `prepare_build_dir()` 双调用。
- **哈希与缓存**：公式/图片/uid 使用 SHA-256（EPUB `dc:identifier` 保留 MD5 + `usedforsecurity=False`）；veraPDF/EPUBCheck 安装包与 jar 双重固定 SHA-256；`bun.lock` 每个包带 sha512 完整性；`constraints.txt` 精确固定，CI 使用 `--only-binary :all:`、`--ignore-scripts`。
- **CI**：workflow 顶层 `contents: read`；release job 校验 tag 名、`git rev-parse` 与 `GITHUB_SHA` 一致、等待所有构建成功且产物数 ≥ 5；`actions` 全部按 commit SHA 锁定；OpenBSD/NetBSD 明确为非阻断参考平台。
- **其他**：`_safe_log_text()` 去控制字符/限长；警告注释 `html_escape()`；`sanitize_svg_ids()`；EPUB 媒体类型嗅探；`strip_epub_css()` 只作用于仓库内 `start.html`（ReDoS 不成立）。

## 4. 残余风险

1. **DNS rebinding TOCTOU**：先解析校验、后连接；已用连接后对端 IP 复核缩小窗口，但要更强保证需沙箱/网络命名空间。
2. **TeX 是宏语言**：`openin_any=p` 依赖 kpathsea 生效；对不可信文档仍建议 `--no-formula` 或容器隔离。
3. **原始 HTML 透传（F-01）**：未做标签白名单；EPUB 脚本与 PDF `javascript:`/`file:` 链接是设计权衡的直接后果。
4. **`start.html` 从当前工作目录读取**：在不可信目录运行预编译二进制会加载该目录的模板；README 要求放在可执行文件旁，代码未强制。
5. **依赖哈希锁定**：CI 已精确固定版本，但未启用 `--require-hashes`，无法防御同一版本被上游替换。
6. **共享缓存目录**：公式缓存已拒绝符号链接/超限条目，但缓存目录本身若被他人可写，仍可造成内容替换（此次只堵住链接与体积两类）。

## 5. 验证记录

- 单元测试：`python -m unittest discover -s tests` → **105 tests OK**（5 项按平台跳过；审计前 91 项，新增 14 项回归测试）
- CLI：`python mdconv.py -h` → 正常
- 探针 1：`<script>`、`<svg><script>`、`javascript:` 链接、`title` 注入、单引号远程图、`<video src>` 在 PDF/EPUB/DOCX 中的处置
- 探针 2：PDF `/Link` 注解的 `/URI javascript:` 与 `/URI file:`；非法端口 CSS `@import` 不再中断 PDF 生成
- 探针 3：EPUBCheck 下载因网络中断失败（3 次重试均 `WinError 10054`），未获得官方校验结果
- 探针 4：不可信 `<style>`/`@import` 进入 EPUB 章节；`--no-remote-images` 下 PDF 正常生成
- 探针 5：单引号 `srcset` 的健壮性（未触发异常，保持原样）
- 差异：`mdconv.py`、`tests/test_security_hardening.py`、`tests/test_ci_tools.py`、`tests/verifier_common.py`、`SECURITY.md` 与本报告

## 6. 声明

本报告是人工静态审计与有限运行时证据的汇总，不构成“项目完全安全”的保证。按用户要求未使用 CodeQL/semgrep/Sonar/Mimosa，因此没有跨文件数据流分析结果可与本报告交叉验证；EPUBCheck 未能在本机跑通，EPUB 结构合规性仍以 CI 的 `tests.yml` 为准。对不可信文档的构建仍建议在沙箱中执行，并优先使用 `--no-remote-images` 与 `--no-formula`。
