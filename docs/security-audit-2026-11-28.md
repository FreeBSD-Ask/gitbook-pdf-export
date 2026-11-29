# 安全审计报告（2026-11-28）

- 审计对象：`gitbook-pdf-export`（分支 `audit/mimosa-2026-11-28`，基于 `3c5f222`）
- 审计范围：仓库全部受跟踪文件 + 新增测试文件；字体二进制仅核对来源与哈希，不做逆向
- 证据边界：Mimosa 与 semgrep 为静态分析；本地单测与 veraPDF/EPUBCheck 为实际运行；SonarCloud 的 Vortex 深度分析在当前组织不可用
- 结论性质：本报告是静态与有限运行时证据的汇总，不构成“项目完全安全”的保证

## 1. 工具回执

### 1.1 Mimosa（密封静态扫描）

| 扫描 | scanId | seal | 结果 | 覆盖 |
|---|---|---|---|---|
| 首次全仓深扫 | `scan-2026-11-28T06-36-29.576Z-10f9d3437eb5` | `sha256:c41feebf99564376e5e56f14bc80deae98b36235c7bbb4094e4a1220ae188d6f` | 13 high / 0 medium / 0 low；inconclusive | partial，5 个文件 |
| 加 `focusFiles` 重扫 | `scan-2026-11-28T06-44-04.917Z-14820d3d96c8` | `sha256:fd2ab6586fe041c3f8fd13d38dac9590ba7698ac2d72d68ff1f89aa663ff1d06` | 13 high；inconclusive | partial，5 个文件 |
| 修复后复扫 | `scan-2026-11-28T08-59-55.242Z-eb5a0d6b4c1e` | `sha256:378ce9ed8dc287fc5b5552b720c73d8846faa28c2af3e7a20c7f680242f42fca` | 12 high；inconclusive | partial，6 个文件 |
| 适配扫描修复后复扫 | `scan-2026-11-28T17-31-15.349Z-54e25f4ad8e8` | `sha256:1ddeae4da17a22032cc6ad6c589d0c2615f6667dd8dce2692aead85cab49f9bc` | 0 finding；仍为 inconclusive | partial，7 个文件 |

四次扫描的 `evidenceBoundary` 均为 `static_only_no_runtime_execution`，`verdictEffect` 均为 `none`；调用图不完整的覆盖缺口持续存在。Mimosa 只索引 Python 源文件，HTML/CSS/JavaScript/YAML/Markdown 由人工全文件审计补齐。

修复后 SSRF 身份从结果中消失，其余为同一组写入路径与公式缓存告警（行号随改动平移）。

### 1.2 semgrep

- 版本：1.187.0
- 规则：`p/security-audit`、`p/python`、`p/javascript`、`p/secrets`，共 326 条
- 修复前：8 条 `python.lang.security.insecure-hash-algorithms-md5.insecure-hash-algorithm-md5`，全部位于 `mdconv.py`
- 修复后：20 个受支持语言的源码文件，0 条 finding
- 说明：semgrep 不解析 HTML/CSS/Markdown/YAML；这些文件由人工审计覆盖。`.mimosa/` 本地基线副本中的旧代码曾被扫出 2 条 `dynamic-urllib-use-detected`，排除本地状态后为 0。

### 1.3 SonarQube

- CLI：`sonarqube-cli 1.13.1`，连接 `https://sonarcloud.io`，组织 `freebsd-ask`
- 项目：`FreeBSD-Ask_gitbook-pdf-export`
- 本地 secrets 扫描：`sonar analyze secrets .` → 未发现密钥（363 ms）
- Vortex 深度分析：`sonar analyze agentic --depth DEEP` 返回 `globalError.kind=forbidden`，提示当前连接不提供 Vortex，19 个文件全部 `skipped`，因此没有新的 Sonar 深扫结果
- **PR #49 的 `SonarCloud Code Analysis`（GitHub App 自动分析）：pass**；复审修复后质量门全部条件 OK（security rating、duplication、hotspots）
- 软件成分分析：`sonar analyze dependency-risks` 返回 SCA 未对当前连接启用（需要管理员与符合条件的套餐）
- 既有 issue：项目上一次扫描遗留 32 条 open/confirmed，按规则归类见第 4 节；这些行号对应旧快照，不等同于当前代码的实时结论

## 2. Mimosa 13 条 finding 逐条复核

### 2.1 公式缓存 path-traversal advisory（6 次出现，2 个身份）

位置（修复前）：`mdconv.py:394`、`450`、`492`、`500`、`511`、`824`。

- 污点来源是环境变量 `MDCONV_FORMULA_CACHE` 与函数参数 `cache_dir`；`svg_name` 由公式内容的十六进制摘要加固定后缀构成，不含用户可控的路径分隔符。
- `cache_dir` 只由本机操作者通过环境变量或调用参数设置，属于本地信任边界。
- 结论：按当前代码不可利用，判定为静态 advisory 的误报；本次仅把摘要从 MD5 改为 SHA-256（见 3.7），不改变缓存路径结构。

### 2.2 写入侧路径穿越（6 次出现，1 个身份）

位置（修复前）：`mdconv.py:337`、`629`、`978`、`1798`、`1857`、`1873`。

- `337`：在 `tempfile.TemporaryDirectory()` 内写固定文件名 `formula.tex`，临时目录由标准库创建。
- `629`：远程图片写入 `images_dir`，文件名是 “SHA-256 前缀 + 净化后的 basename + 扩展名”，扩展名来自固定映射或 `splitext`，不含路径分隔符。
- `978`、`1798`、`1857`、`1873`：写 `build_dir` 下的合并 HTML、summary、final HTML、pdf HTML；`build_dir` 来自 CLI `-o/--output`，是本地操作者输入。
- 结论：不构成可利用的写入穿越，判定为误报/设计内行为。
- 关联风险：`prepare_build_dir()` 会无条件 `rmtree` 输出目录，`-o` 误指文档目录、其祖先、当前目录、主目录或文件系统根时可能删除源数据。已在 3.4 增加拒绝规则。

### 2.3 SSRF（1 次出现）

位置（修复前）：`mdconv.py:618`。

- `src` 来自 Markdown，原实现直接 `urllib.request.urlopen`，未限制目标主机解析后的地址；30 秒超时之外没有大小与内容类型限制。
- 下载失败时保留原始 URL，WeasyPrint 生成 PDF 时会再次抓取，绕过下载阶段的任何校验；原始 HTML/CSS 里的 `url(http://...)` 同样可被渲染器抓取。
- 结论：确认成立（在“构建不可信文档”的威胁模型下）。修复见 3.2。

## 3. 已实施修复

### 3.1 文档路径收敛（读取侧穿越）

新增 `resolve_within(base_dir, rel_path)`：用 `realpath` 解析后比较公共前缀，`../`、目录外绝对路径与指向目录外的符号链接一律返回 `None`。应用于：

- `SUMMARY.md` 条目与 `SUMMARY.md` 文件本身（含符号链接）；
- Markdown 本地图片引用：越界时不复制、不保留原路径，替换为透明占位图；
- `book-logo.png`。

越界章节会在输出中留下 `<!-- Warning: 章节路径越界，已跳过: ... -->`，越界图片会打印提示。

### 3.2 远程图片抓取策略（SSRF）

- 仅允许 `http/https`；主机名解析出的全部地址必须是公网地址（`ipaddress.is_global`），拒绝回环、私网、链路本地、云元数据与保留段；
- 自定义重定向处理器对每个 `Location` 重新校验，并拒绝 `ftp` 等协议；
- 单张响应上限 20 MiB，超限中止；响应必须是受支持的图片格式（PNG/JPEG/GIF/WebP/SVG）；
- 下载失败或被拒绝时替换为 1×1 透明 PNG data URI，杜绝“保留原始 URL → WeasyPrint 再次抓取”的绕过；
- PDF 渲染阶段新增 `build_pdf_url_fetcher()`：`http(s)` 仍只允许公网，`file:` 只允许仓库资源与构建目录，其余协议拒绝；覆盖原始 HTML/CSS 中的远程引用；
- 新增 `--no-remote-images`：完全不发起远程请求，直接使用占位图；
- 内网文档可用 `MDCONV_ALLOW_PRIVATE_REMOTE=1` 放行私网地址（显式选择退路）。

### 3.3 TeX 文件读取限制

- 以 `cwd=临时目录` + 相对文件名 `formula.tex` 调用引擎，避免绝对主文件名被 paranoid 模式拒绝；
- 子进程环境默认 `openin_any=p`、`openout_any=p`（kpathsea paranoid），禁止 `\input{/etc/passwd}` 一类绝对路径与 `..`；调用方显式设置的环境变量优先；
- 原有 `shell-escape` 未启用、120 秒超时、独立临时目录保持不变。

### 3.4 输出目录保护

`_check_output_dir()` 在 `rmtree` 之前拒绝：

- 文件系统根、用户主目录、当前工作目录；
- 文档目录本身及其祖先目录。

`main()` 与 `prepare_build_dir()` 都会调用；`-o` 指向上级目录删除源文档的路径被阻断。

### 3.5 HTML 注释注入与告警文本

章节越界、文件缺失与处理异常写入 HTML 注释前统一 `html_escape`，避免路径或异常文本中的 `-->` 破坏文档结构。

### 3.6 供应链哈希固定

- `tests/verapdf_cli.py`：固定 veraPDF 1.30.4 安装包与解包后 CLI jar 的 SHA-256；缓存命中与解包后都校验，不匹配删除缓存并中止。
- `tests/epubcheck_cli.py`：固定 EPUBCheck 5.2.1 发行包与 `epubcheck.jar` 的 SHA-256；同样对缓存与解包结果校验。
- `.github/workflows/build-binaries.yml`：Windows GTK 安装包下载后校验 SHA-256。
- 固定值均来自本次对官方地址的完整下载，并用 `zipfile.testzip()` 核对压缩包 CRC；四个固定值与实际文件逐一比对通过。

### 3.7 哈希算法与 CI 加固

- `mdconv.py` 内 8 处 MD5 全部改为 SHA-256（公式缓存键、远程图片名、本地图片名、EPUB 标识、字体/图片 uid）；截断长度不变。公式缓存键变化会让旧 MD5 缓存失效一次，属预期。
- `.github/workflows/tests.yml`：`bun install --frozen-lockfile --ignore-scripts`；pip 安装改为 `--only-binary :all:`。
- `.github/workflows/build-binaries.yml`：Ubuntu/Windows 的 pip 安装改为 `--only-binary :all:`；FreeBSD/OpenBSD/NetBSD 受平台 wheel 供应限制，保留原命令并在报告中说明。
- `tools/mathjax/render.mjs`：`parseFloat` → `Number.parseFloat`。
- `.gitignore`：新增 `*.mimosa*`，本地扫描/钩子状态不再出现在 `git status`。

### 3.8 文档

- `README.md` 命令行表新增 `--no-remote-images`。
- `SECURITY.md` 更新不可信文档处理建议：路径收敛、远程图片策略、TeX paranoid 模式、输出目录保护与两个跳过开关。
- `AGENTS.md` 的公式缓存说明由 MD5 改为 SHA-256。

## 4. SonarQube 既有 32 条 issue 复核

这些 issue 来自项目上一次 Sonar 扫描的旧快照，行号与当前代码不完全对应；Vortex 当前不可用，无法用新扫描覆盖。

| 规则 | 数量 | 复核结论 | 处理 |
|---|---|---|---|
| `pythonsecurity:S8707` | 11 | CLI 输出目录与构建产物路径来自本地操作者；读侧已限制在 `docdir`/`build_dir` 内，写侧由 `_check_output_dir()` 保护 | 设计内/误报；不改成对本地操作者设防 |
| `jssecurity:S8707` | 1 | `render.mjs` 的 `outPath` 由 mdconv 传入的临时路径决定；独立 CLI 写入指定路径是设计行为 | 设计内/误报 |
| `python:S4790` | 2 | MD5 非加密用途，但存在缓存投毒/碰撞风险 | 已改为 SHA-256 |
| `python:S8786` | 1 | `strip_epub_css()` 正则作用于仓库内 `start.html`，不接收外部输入；CodeQL 已有同类说明 | 设计内；保留注释，未引入复杂解析器 |
| `javascript:S7773` | 2 | `parseFloat` 的旧式全局调用 | 已改为 `Number.parseFloat` |
| `githubactions:S6505` | 1 | `bun install` 生命周期脚本 | 已加 `--ignore-scripts` |
| `githubactions:S8541` | 7 | pip 可能执行 sdist 构建脚本 | Ubuntu/Windows 已加 `--only-binary :all:`；*BSD 因 wheel 供应保留 |
| `githubactions:S8544` | 7 | 依赖未做哈希锁文件 | 未完全解决；`requirements.txt` 用 `~=` 锁定大版本，PyInstaller 仍未固定。建议后续引入 `pip-compile --generate-hashes` 与 SBOM（`docs/改进建议书.md` 已列为 P1） |

## 5. 人工补充发现（未被 Mimosa 覆盖）

| 编号 | 发现 | 位置 | 结论 | 处理 |
|---|---|---|---|---|
| M-01 | `SUMMARY.md` 条目可读文档目录之外的文件 | `process_single_markdown_file()` / `main()` | 确认（读取侧穿越） | `resolve_within` 收敛 |
| M-02 | Markdown 本地图片 `../` 可把宿主机文件复制进导出结果 | `convert_local_paths_worker()` | 确认（读取侧穿越） | 收敛 + 占位图 |
| M-03 | 下载失败的远程图片保留原 URL，PDF 渲染器二次抓取；原始 HTML/CSS 的远程引用不受下载策略约束 | `download_remote_image()` / PDF 渲染 | 确认（SSRF 绕过） | 占位图 + PDF fetcher |
| M-04 | TeX `\input` 可读宿主机文件 | `render_latex_to_svg()` | 确认（SECURITY.md 已披露的残余能力） | `openin_any=p` + 相对输入 |
| M-05 | `-o` 指向文档目录/上级/主目录时 `rmtree` 删除源数据 | `prepare_build_dir()` | 确认（破坏性操作） | `_check_output_dir()` |
| M-06 | 告警 HTML 注释可被路径中的 `-->` 截断 | 警告/异常分支 | 低危 | `html_escape` |
| M-07 | veraPDF/EPUBCheck/GTK 下载无完整性校验 | `tests/*.py`、workflow | 供应链风险 | SHA-256 固定 |
| M-08 | MD5 用于缓存键与标识 | `mdconv.py` | 低危（碰撞/投毒） | SHA-256 |
| M-09 | `.mimosa/` 本地状态未忽略 | 仓库根 | 卫生问题 | `.gitignore` |

## 6. 验证记录

- 单元测试：`python -m unittest discover -s tests -v` → **91 tests OK**（3 项按平台/环境跳过：Windows 无 mkfifo、未提供本地制品路径、POSIX 大写变量确认；MathJax 三项实际执行）
- GitHub Actions（PR #49 head `26de96a`）：Ubuntu/Windows/FreeBSD/OpenBSD/NetBSD、CodeQL、Unit tests、**SonarCloud Code Analysis 全部实际 pass**
- Sourcery：21 条评审评论已通过 `@sourcery-ai resolve` 全部 resolve；新评审触发被 250,000 字符/7 天配额拒绝，需等到 2026-12-05
- CLI：`python mdconv.py -h` → 正常
- PDF/A-4：`tests/verapdf_cli.py final.pdf -f 4` → **PASS**
- PDF/UA-1：`tests/verapdf_cli.py final-ua.pdf -f ua1` → **PASS**
- EPUB：`epubcheck 5.2.1` → **0 fatals / 0 errors / 0 warnings**
- semgrep：修复后 0 findings（27 个受支持文件，332 条规则）
- Mimosa 最终复扫：0 finding（`scan-2026-11-28T17-31-15.349Z-54e25f4ad8e8`，seal `sha256:1ddeae4d...`）；`completeness=partial`、`runStatus=inconclusive`，不能据此宣称项目安全
- Sonar secrets：0 findings
- 哈希固定：EPUBCheck zip/jar、veraPDF installer/jar 四个固定值与实际下载文件全部一致

## 7. 残余风险与未解决项

1. **DNS rebinding**：远程图片下载在连接后额外核对了实际对端地址（配置代理时跳过），缩小了校验/连接窗口；PDF 渲染期 fetcher 关闭了重定向，但仍是先解析校验再连接，理论上存在同一 TOCTOU。需要更强保证时应在沙箱/网络命名空间中构建不可信文档。
2. **TeX 仍是宏语言**：`openin_any=p` 依赖 kpathsea（TeX Live 生效；MiKTeX 可能忽略环境变量）。对不可信文档仍建议 `--no-formula` 或容器隔离。
3. **原始 HTML 透传**：`escape=False` 是 GitBook 兼容性的设计选择；PDF fetcher 限制了远程与本地 `file:` 读取范围，但未做标签级白名单。
4. **输出目录保护的范围**：只拒绝根、主目录、当前目录、文档目录及其祖先；`-o` 指向另一个无关的非空目录仍会清空，这是 CLI 的显式行为，使用前需确认。
5. **`start.html` 从当前工作目录读取**：在不可信目录运行预编译二进制时，会使用该目录下的模板。README 已要求把模板放在可执行文件旁，但代码未强制。
6. **Sonar 深度分析缺口**：Vortex 与 SCA 在当前 SonarCloud 组织不可用；32 条既有 issue 是旧快照，不能替代对当前分支的实时扫描。GitHub App 的 `SonarCloud Code Analysis` 已对 PR #49 实际运行并通过质量门，但它使用内建规则集与自动分析，不等同于 Vortex 的跨文件深度分析。
7. **依赖哈希锁定**：CI 已通过 `constraints.txt` 固定直接依赖与 PyInstaller 的精确版本，并对支持 wheel 的 runner 使用 `--only-binary :all:`；但尚未引入 `--require-hashes`，无法防御同一精确版本被上游替换。`bun.lock` 的包来自 `registry.npmmirror.com`（lockfile 带 sha512）。这些属于既有供应链债务，已在改进建议书中列为 P1。
8. **EPUB `<picture>` 占位边界**：远程图片被替换为占位图后，`<source>` 元素仍可能保留在 `<picture>` 内；当前样本未触发 EPUBCheck 报错，复杂 `<picture>` 文档需要在 CI 中继续用 EPUBCheck 把关。

## 8. 复现命令

```sh
# Mimosa（本地 MCP）
# security_scan_start(project=<repo>, depth="deep", focusFiles=[...])

# semgrep
semgrep scan --config=p/security-audit --config=p/python \
  --config=p/javascript --config=p/secrets --no-git-ignore \
  --exclude=.git --exclude=.mimosa --exclude=fonts \
  --exclude=tools/mathjax/node_modules .

# Sonar（需已登录且套餐支持对应能力）
sonar analyze secrets .
sonar analyze agentic -p FreeBSD-Ask_gitbook-pdf-export --depth DEEP --format json
sonar list issues -p FreeBSD-Ask_gitbook-pdf-export --statuses OPEN,CONFIRMED

# 回归
python -m unittest discover -s tests -v
python tests/verapdf_cli.py <build>/final.pdf -f 4
python tests/verapdf_cli.py <build>/final-ua.pdf -f ua1
python tests/epubcheck_cli.py <build>/final.epub
```

## 9. ZCode 适配版 Claude Security 补充扫描

- 工具：`claude-security-zcode`（ZCode 原生移植，**不是 Anthropic 官方管道**）
- 力度：`high`；`max_concurrency=2`；组件 5；源文件 13；候选 13；进入面板 0
- 结果：`verified` 0 条；`unconfirmed` 13 条。没有候选达到 high/critical 的三票门槛，全部为仅静态判断，不能表述为官方 verified。
- 产物：`CLAUDE-SECURITY-20261128-144625/CLAUDE-SECURITY-RESULTS.md` 与 `.jsonl`（目录自带 `.gitignore`）

| ID | 位置 | 严重度 | 处置 |
|---|---|---|---|
| ADAPTED-01 | `build-binaries.yml:255` | medium | release job 增加 `actions: read`，并在发布前校验 `release_tag` 必须由同名 tag 触发 |
| ADAPTED-02 | `build-binaries.yml:53` | medium | 新增 `constraints.txt` 精确固定直接依赖与 PyInstaller；`--only-binary :all:` |
| ADAPTED-03 | `build-binaries.yml:157` | medium | FreeBSD 的 EbookLib/pypdf 加精确约束与 `--only-binary :all:` |
| ADAPTED-04 | `build-binaries.yml:336` | medium | 发布前校验 tag 指向 `GITHUB_SHA`，不允许从任意分支覆盖既有 tag |
| ADAPTED-05 | `mdconv.py:366` | medium | PDF fetcher 设 `allow_redirects=False`，302 不再绕过校验 |
| ADAPTED-06 | `mdconv.py:813` | medium | 下载连接后核对实际对端 IP；配置代理时跳过；PDF 渲染期 TOCTOU 仍作为残余风险 |
| ADAPTED-07 | `epubcheck_cli.py:67` | low | 缓存改到用户目录 0700；`sha256_file` 拒绝非普通文件与 >128MiB；`O_NOFOLLOW` |
| ADAPTED-08 | `verapdf_cli.py:79` | low | 同上；新增 `EPUBCHECK_CACHE` 以便 CI 定向缓存 |
| ADAPTED-09 | `tests.yml:47` | low | `bun-version` 固定为 `1.4.5` |
| ADAPTED-10 | `mdconv.py:886` | low | URL 日志改用 `_redact_url`，文本经 `_safe_log_text` 去除换行/控制字符 |
| ADAPTED-11 | `mdconv.py:2141` | low | `--no-remote-images` 现在也传给 PDF fetcher，远程请求完全禁用 |
| ADAPTED-12 | `mdconv.py:886` | low | 失败/拒绝消息只打印脱敏后的 URL（去掉 userinfo、查询串、片段） |
| ADAPTED-13 | `build-binaries.yml:159` | low | 移除 FreeBSD 单测的 `|| true`，测试失败会阻断发布 |

## 10. 声明

Mimosa 的 `runStatus=inconclusive` 与 `completeness=partial` 仍成立：调用图不完整，且引擎只索引 Python。semgrep 的结果受规则集与语言支持范围限制。SonarCloud 的 Vortex/SCA 未能在当前连接运行；PR #49 的 GitHub App 自动分析质量门已实际 pass，但两者不等价。因此本报告只能说明“已检查的范围内未发现更多可利用问题，且已修复确认的问题”，不能说明项目不存在其他漏洞；对不可信文档的构建仍应在沙箱中执行。
