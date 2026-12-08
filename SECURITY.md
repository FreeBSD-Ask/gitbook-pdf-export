# 安全政策

## 支持的版本

只为最新发布版本与 main 分支提供安全修复，旧版本不单独打补丁。

| 版本 | 支持情况 |
|:---|:---|
| 最新 release | ✅ 接收安全修复 |
| main 分支 | ✅ 开发中，先于 release 修复 |
| 旧版本 | ❌ 请升级到最新版 |

## 报告漏洞

请使用 GitHub 私密漏洞报告，**不要在公开 issue 中描述漏洞细节**：

https://github.com/FreeBSD-Ask/gitbook-pdf-export/security/advisories/new

报告时请尽量附上：

- 版本号（或 commit）、操作系统与 Python 版本；
- 复现步骤和最小复现文档（Markdown 片段即可）；
- 影响范围与可能的修复思路。

维护者会尽力在几个工作日内确认并给出评估；修复随下一个 release 发布，严重程度越高优先级越高。修复发布前请勿公开披露。

## 影响范围

以下属于本工具的安全边界，相关漏洞请报告：

- `mdconv.py` 及预编译二进制中的命令执行、路径逃逸、拒绝服务；
- CI 脚本 `tests/verapdf_cli.py`、`tests/epubcheck_cli.py` 的工具下载与校验逻辑（供应链）；
- 依赖声明（`requirements.txt`）中被依赖版本实际引入的可利用缺陷。

## 处理不可信文档的提示

本工具按设计会处理文档中的全部内容，导出来源不明的文档时请注意：

- `SUMMARY.md` 条目与 Markdown 图片引用被限制在文档根目录内，`../` 与目录外的绝对路径会被跳过；`book-logo.png` 与 `SUMMARY.md` 本身也不接受指向目录外的符号链接；
- 文档中的 `http/https` 图片地址会在导出时被自动下载（`urllib`，30 秒超时）。默认只允许解析到公网地址的主机、重定向目标同样校验、单张上限 20 MiB，且响应必须是受支持的图片格式；PDF 渲染阶段也会按同一策略拦截原始 HTML/CSS 中的远程引用，并关闭渲染期重定向。内网文档可设 `MDCONV_ALLOW_PRIVATE_REMOTE=1` 放行私网地址；完全禁止外部请求用 `--no-remote-images`（同时约束 PDF 渲染期 fetcher）；
- 公式会交给系统 TeX 引擎（xelatex/lualatex/pdflatex）与 dvisvgm 编译。调用已限制在独立临时目录、未启用 `shell-escape`、有超时，并默认设置 kpathsea `openin_any=p` / `openout_any=p` 限制绝对路径与 `..`；但 TeX 本身仍是宏语言，建议对不可信文档用沙箱或容器运行；
- 可用 `--no-formula` 跳过公式渲染、`--no-remote-images` 跳过远程图片，减少外部程序与网络调用；
- 原始 HTML 会原样进入产物（`escape=False` 是 GitBook 兼容性的设计选择）：文档里的 `<script>`、事件属性（`onerror` 等）、`javascript:` 与 `file:` 链接不会被过滤，可能原样出现在 EPUB 章节和 PDF 的链接注解中，脚本化 EPUB 阅读器或 PDF 阅读器点击时可能执行/打开它们；`<style>` 也会进入 EPUB 章节。导出不可信文档时请在沙箱中构建，复核产物后再分发；
- 公式缓存目录（默认 `~/.cache/mdconv/formulas`，可用 `MDCONV_FORMULA_CACHE` 覆盖）属于本地信任边界：不要把该变量指向他人可写的共享目录；缓存命中会拒绝符号链接与超限条目，但目录内容被替换仍会进入导出结果；
- 输出目录会被清空，`-o` 指向文档目录、其祖先目录、当前目录、用户主目录或文件系统根目录时会拒绝执行。

这些属于设计行为，本身不算漏洞；但如果能以未预期的方式绕过上述限制（例如不带 `shell-escape` 仍执行命令），请按上文报告。

## 预编译二进制

Releases 附带 `SHA-256SUMS`，下载后请校验：

```sh
sha256sum -c SHA-256SUMS
```
