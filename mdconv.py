#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import shutil
import stat
import re
import time
import contextlib
import argparse
import hashlib
from urllib.parse import urlparse, unquote
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing
from multiprocessing import Manager

# WeasyPrint 在导入阶段就会 dlopen 系统的 pango/cairo；只做 HTML/EPUB/Word
# 或仅运行 -h 的环境（例如没有 GTK 的 Windows arm64）不需要它，故延迟导入

import mistune
from mistune.util import striptags
from pygments import highlight
from pygments.lexers import get_lexer_by_name
from pygments.lexers.shell import BashLexer
from pygments.formatters import html as pygments_html_formatter
from pygments.token import Generic, Name, Text, Whitespace
from pygments.lexer import bygroups

from ebooklib import epub
from bs4 import BeautifulSoup, NavigableString, Tag

# 新增 imports
import urllib.request
import urllib.error
import mimetypes
import io
import ipaddress
import socket
import subprocess
import tempfile
import uuid
from html import escape as html_escape, unescape as html_unescape
from concurrent.futures import ThreadPoolExecutor

# 常量定义
BUILD_DIR = 'build'
SUMMARY_FILE = 'SUMMARY.md'
DEFAULT_TOC_FILE = 'mu-lu.md'
START_HTML = 'start.html'
FINAL_HTML = 'final.html'
# 供 PDF 排版使用的 HTML（含封面页与目录页，EPUB/Word 不读它）
PDF_HTML = 'pdf.html'
FINAL_PDF = 'final.pdf'
# 无障碍版本：tagged PDF/UA-1（与 PDF/A-4 分别渲染）
FINAL_PDF_UA = 'final-ua.pdf'
FINAL_EPUB = 'final.epub'
FINAL_DOCX = 'final.docx'
CSS_DIR = 'css'

# PDF 书签与目录的默认深度（Markdown 标题级别：1 = 章标题，2 = 节标题）
DEFAULT_BOOKMARK_DEPTH = 2
TOC_PAGE_TITLE = '目录'

# 远程图片抓取策略：只允许公网 http(s)，单张上限 20 MiB（与改进建议书 P1 一致）
REMOTE_IMAGE_MAX_BYTES = 20 * 1024 * 1024
REMOTE_IMAGE_TIMEOUT = 30
# 远程图片被策略拒绝或下载失败时的占位图（1x1 透明 PNG data URI）。
# 不能保留原始 URL：WeasyPrint 生成 PDF 时会再次抓取，绕过下载阶段的校验。
REMOTE_IMAGE_PLACEHOLDER = (
    'data:image/png;base64,'
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQAB'
    'pfZFQAAAAABJRU5ErkJggg=='
)

# 公式 SVG 的持久缓存目录（独立于 build，重复构建无需重新渲染）
# 优先读取环境变量（多进程 worker 通过它继承主进程的设置）
_DEFAULT_FORMULA_CACHE_DIR = os.path.join(
    os.path.expanduser('~'), '.cache', 'mdconv', 'formulas')
FORMULA_CACHE_DIR = (
    os.environ.get('MDCONV_FORMULA_CACHE') or _DEFAULT_FORMULA_CACHE_DIR)
# 缓存条目格式版本：改动缓存内容/写入方式时递增，隔离新旧版本进程
FORMULA_CACHE_FORMAT = 'v2'

# 全局变量，会在每个子进程中重新初始化
IMAGES_DIR = None

LATEX_ENGINE = None

# BSD（FreeBSD/OpenBSD/NetBSD 等）专有及常用命令词表，
# 用于 shell 代码块高亮：行首 # 或 $ 提示符后接这些命令词时，命令名高亮为命令色
BSD_COMMANDS = frozenset({
    # 包管理与系统更新
    'pkg', 'pkg-install', 'pkg-search', 'pkg-delete', 'pkg-remove', 'pkg-info',
    'pkg-update', 'pkg-upgrade', 'pkg-clean', 'pkg-which', 'pkg-query',
    'pkg-check', 'pkg-lock', 'pkg-repo', 'pkg-version', 'pkg-audit',
    'portsnap', 'freebsd-update', 'portmaster', 'portupgrade',
    # 权限与用户
    'doas', 'sudo', 'su', 'pw', 'chpass', 'adduser', 'deluser', 'groups',
    # 服务与系统控制
    'service', 'sysrc', 'sysctl', 'kldload', 'kldunload', 'kldstat', 'rcorder',
    'dmesg', 'kenv', 'jail', 'jls', 'jexec', 'jailhouse', 'rctl', 'procctl',
    'capsicumctl', 'setfib', 'chroot', 'watch', 'dump', 'restore', 'dumpfs',
    'snapinfo', 'camcontrol', 'atacontrol', 'smartctl', 'diskinfo',
    # 文件系统与存储
    'zfs', 'zpool', 'zdb', 'zinject', 'ztest', 'arcstat', 'arc_summary',
    'gpart', 'glabel', 'gmirror', 'gstripe', 'gconcat', 'graid', 'geli',
    'gvirstor', 'mdconfig', 'mdmfs', 'newfs', 'newfs_msdos', 'tunefs',
    'growfs', 'fsck', 'fsck_ffs', 'mount', 'umount', 'swapctl', 'swapon',
    'swapoff', 'quotacheck', 'repquota', 'edquota', 'rwhod', 'nfsstat',
    'nfsiod', 'showmount', 'mountd', 'autounmountd', 'automount',
    # 网络与防火墙
    'ifconfig', 'netstat', 'route', 'dhclient', 'resolvconf', 'wpa_cli',
    'wpa_supplicant', 'ppp', 'pfctl', 'pflogd', 'ipfw', 'ipf', 'tcpdump',
    'ping', 'ping6', 'traceroute', 'traceroute6', 'mtr', 'dig', 'host',
    'nslookup', 'ssh', 'scp', 'sftp', 'rsync', 'curl', 'wget', 'fetch',
    'sockstat', 'lsof', 'ss', 'arp', 'ndp', 'mcast', 'tcpdrop',
    # 虚拟化与容器
    'bhyve', 'bhyvectl', 'bhyveload', 'vm', 'vm-bhyve', 'cbmd', 'qemu-system-x86_64',
    'podman', 'docker', 'pot', 'iocage', 'ezjail-admin', 'qjail',
    # 引导与基础
    'gptboot', 'efibootmgr', 'bootcontrol', 'boot0cfg', 'fdisk', 'bsdinstall',
    'bsdconfig', 'nextboot', 'loadfont', 'kbdmap', 'vidfont',
    # 常用 Unix 工具（提示符场景高频）
    'git', 'make', 'cmake', 'meson', 'ninja', 'clang', 'cc', 'gcc', 'gdb', 'lldb',
    'python', 'python3', 'pip', 'perl', 'awk', 'sed', 'grep', 'rg', 'find', 'tar',
    'cp', 'mv', 'rm', 'ln', 'mkdir', 'rmdir', 'chmod', 'chown', 'chflags',
    'ls', 'cat', 'head', 'tail', 'less', 'more', 'nano', 'vi', 'vim', 'ee',
    'ps', 'top', 'htop', 'kill', 'killall', 'pkill', 'pgrep', 'nice', 'time',
    'dd', 'tee', 'xargs', 'sort', 'uniq', 'wc', 'diff', 'patch', 'du', 'df',
    'stat', 'readlink', 'realpath', 'basename', 'dirname', 'env', 'export',
    'history', 'tmux', 'screen', 'crontab', 'at', 'logger', 'news', 'man',
    'apropos', 'which', 'whereis', 'whois', 'unzip', 'zip', 'gzip', 'bzip2',
    'xz', 'zstd', 'sha256', 'sha512', 'md5', 'openssl', 'ssh-keygen',
    'systemd-analyze', 'apt', 'apt-get', 'dpkg', 'dnf', 'brew',
})


def _bsd_command_token(lexer, match, ctx):
    """提示符后的首词：命中 BSD 命令词表则按命令名高亮，否则按普通文本处理"""
    word = match.group(0)
    base = word.rstrip('/:').rsplit('/', 1)[-1].lower()
    if base in BSD_COMMANDS:
        yield match.start(), Name.Function, word
    else:
        yield match.start(), Text, word


class BsdShellLexer(BashLexer):
    """面向 BSD 文档的 shell 词法分析器

    在 Bash 词法基础上增加提示符规则：行首 "# " 或 "$ " 后接空格与命令词，
    且该词命中 BSD_COMMANDS 词表时，将命令名高亮为命令色；
    "#" 后接非命令词时仍按 Bash 注释处理。
    """
    name = 'BSD Shell'
    aliases = ['bsd-shell', 'freebsd-shell', 'freebsd']
    filenames = []

    tokens = {
        'root': [
            # 行首 #/$ 提示符 + 空格 + 首个命令词
            (r'(?m)^([#$])([ \t]+)([^\s;&|]+)',
             bygroups(Generic.Prompt, Whitespace, _bsd_command_token)),
            # 行首 #/$ 提示符 + 空格（后续内容按 Bash 规则处理）
            (r'(?m)^([#$])([ \t]+)', bygroups(Generic.Prompt, Whitespace)),
        ] + BashLexer.tokens['root'],
    }


def find_latex_engine():
    """查找可用的 LaTeX 引擎（优先 xelatex > lualatex > pdflatex）"""
    global LATEX_ENGINE
    if LATEX_ENGINE is not None:
        return LATEX_ENGINE if LATEX_ENGINE else None
    # 子进程通过环境变量继承主进程的检测结果，避免每个 worker 重复检测
    env_engine = os.environ.get('MDCONV_LATEX_ENGINE')
    if env_engine is not None:
        LATEX_ENGINE = env_engine
        return env_engine if env_engine else None
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    for engine in ['xelatex', 'lualatex', 'pdflatex']:
        try:
            result = subprocess.run(
                [engine, '--version'],
                capture_output=True, timeout=10,
                creationflags=creation_flags
            )
            if result.returncode == 0:
                LATEX_ENGINE = engine
                os.environ['MDCONV_LATEX_ENGINE'] = engine
                return engine
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            continue
    LATEX_ENGINE = ''
    os.environ['MDCONV_LATEX_ENGINE'] = ''
    return None


def find_dvisvgm():
    """查找 dvisvgm 工具"""
    # 子进程通过环境变量继承主进程的检测结果
    env_dvisvgm = os.environ.get('MDCONV_DVISVGM')
    if env_dvisvgm is not None:
        return env_dvisvgm == '1'
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    try:
        result = subprocess.run(
            ['dvisvgm', '--version'],
            capture_output=True, timeout=10,
            creationflags=creation_flags
        )
        if result.returncode == 0:
            os.environ['MDCONV_DVISVGM'] = '1'
            return True
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    os.environ['MDCONV_DVISVGM'] = '0'
    return False


# 可选的 MathJax + Bun 公式后端：没有 LaTeX 时用它渲染公式。
# MathJax 的 newcm 字体不含 CJK 字形，含中文的公式仍需 LaTeX。
MATHJAX_TOOL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'tools', 'mathjax')
MATHJAX_RENDERER = os.path.join(MATHJAX_TOOL_DIR, 'render.mjs')
MATHJAX_RENDERER_CMD = None


def find_mathjax_renderer():
    """查找 MathJax 渲染脚本（需要 bun，且 tools/mathjax 已执行 bun install）

    MDCONV_MATHJAX_RENDERER 可显式指定脚本路径（设为空字符串表示禁用）。
    检测结果写入环境变量，供多进程 worker 复用。
    """
    global MATHJAX_RENDERER_CMD
    if MATHJAX_RENDERER_CMD is not None:
        return MATHJAX_RENDERER_CMD or None
    env_renderer = os.environ.get('MDCONV_MATHJAX_RENDERER')
    if env_renderer is not None:
        MATHJAX_RENDERER_CMD = env_renderer
        return env_renderer or None
    if (shutil.which('bun') and os.path.isfile(MATHJAX_RENDERER)
            and os.path.isdir(os.path.join(MATHJAX_TOOL_DIR, 'node_modules'))):
        MATHJAX_RENDERER_CMD = MATHJAX_RENDERER
        os.environ['MDCONV_MATHJAX_RENDERER'] = MATHJAX_RENDERER
        return MATHJAX_RENDERER_CMD
    MATHJAX_RENDERER_CMD = ''
    os.environ['MDCONV_MATHJAX_RENDERER'] = ''
    return None


def select_formula_backend(has_cjk=False, policy=None):
    """按 --formula-engine 策略选择后端，返回 latex / mathjax / None

    auto（默认）：LaTeX 优先；没有 LaTeX 时，不含中文的公式退回 MathJax，
    含中文的公式保留原文（MathJax 字体缺 CJK 字形）。
    policy 缺省时读取 MDCONV_FORMULA_ENGINE，供无法依赖环境的 worker 显式传入。
    """
    if policy is None:
        policy = os.environ.get('MDCONV_FORMULA_ENGINE') or 'auto'
    latex = find_latex_engine()
    if policy == 'latex':
        return 'latex' if latex else None
    mathjax = find_mathjax_renderer()
    if policy == 'mathjax':
        return 'mathjax' if mathjax else None
    if latex:
        return 'latex'
    if mathjax and not has_cjk:
        return 'mathjax'
    return None


def _is_within(base, path):
    """判断 path 是否位于 base 目录内（realpath 比较，符号链接也无法逃逸）"""
    try:
        base_real = os.path.realpath(os.path.abspath(base))
        path_real = os.path.realpath(os.path.abspath(path))
        common = os.path.commonpath([base_real, path_real])
    except (OSError, ValueError):
        return False
    return os.path.normcase(common) == os.path.normcase(base_real)


def resolve_within(base_dir, rel_path):
    """把文档中的相对路径解析为 base_dir 内的绝对路径，越界返回 None

    SUMMARY.md 条目与 Markdown 图片引用都来自文档仓库；把 ../ 或绝对路径
    解析到文档目录之外会把宿主机上的文件读进导出结果，因此统一收敛。
    """
    if not rel_path or '\x00' in rel_path:
        return None
    target = os.path.join(os.path.abspath(base_dir), rel_path)
    if not _is_within(base_dir, target):
        return None
    # 返回解析后的真实路径：调用方稍后打开/复制时不再跟随可能被替换的符号链接
    return os.path.realpath(target)


def resolve_image_within(book_root, chapter_dir, rel_path):
    """解析章节内的本地图片：相对章节目录，但必须仍位于书籍根目录内

    GitBook 常把共享图片放在书籍根目录的 img/ 下，章节用 ../img/x.png 引用；
    因此不能把 chapter_dir 当作包含边界，边界应是整本书的根目录。
    """
    if not rel_path or '\x00' in rel_path:
        return None
    target = os.path.abspath(os.path.join(
        os.path.abspath(chapter_dir), rel_path))
    if not _is_within(book_root, target):
        return None
    return os.path.realpath(target)


def _is_public_ip(address):
    """地址是否为公网地址（回环、私网、链路本地、保留段均返回 False）"""
    try:
        # IPv6 链路本地地址可能带 %zone 后缀
        return ipaddress.ip_address(address.split('%', 1)[0]).is_global
    except ValueError:
        return False


def _response_peer(resp):
    """返回 urllib 响应实际连接的 IP；无法取得时返回 None"""
    try:
        return resp.fp.raw._sock.getpeername()[0]
    except (AttributeError, OSError, IndexError):
        return None


def validate_remote_image_url(url):
    """校验远程图片 URL：仅允许 http/https 且解析结果全部为公网地址

    文档里的图片地址由作者控制，直接抓取会让导出过程变成 SSRF 跳板
    （内网服务、云元数据端点、本机端口）。返回 None 表示拒绝；
    MDCONV_ALLOW_PRIVATE_REMOTE=1 时为内网文档场景放行私网地址。
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return None
        if os.environ.get('MDCONV_ALLOW_PRIVATE_REMOTE') == '1':
            return url
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        infos = socket.getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError, UnicodeError):
        return None
    if not infos:
        return None
    if any(not _is_public_ip(info[4][0]) for info in infos):
        return None
    return url


def _redact_url(url):
    """日志中只保留协议、主机与路径，去掉 userinfo、查询串和片段"""
    try:
        parsed = urlparse(url)
    except (ValueError, TypeError):
        return '<invalid-url>'
    host = parsed.hostname or ''
    if not host:
        return '<invalid-url>'
    # 端口非法（超范围/非数字）时 parsed.port 会抛 ValueError：日志脱敏必须
    # 是全函数（不得因输入异常而抛出），退化为不带端口的形式
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port:
        host = f'{host}:{port}'
    return f'{parsed.scheme}://{host}{parsed.path}'


def _safe_log_text(text, limit=300):
    """去掉换行与控制字符，限制长度，避免日志注入"""
    cleaned = ''.join(ch if ch.isprintable() else ' ' for ch in str(text))
    return cleaned[:limit]


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """重定向目标同样要走远程图片策略（urllib 默认还允许 ftp）"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if validate_remote_image_url(newurl) is None:
            raise urllib.error.HTTPError(
                newurl, code, '远程图片重定向目标不在允许范围内',
                headers, fp)
        return super().redirect_request(
            req, fp, code, msg, headers, newurl)


def build_pdf_url_fetcher(allowed_file_roots, allow_remote=True):
    """构造 PDF 渲染期的资源抓取器，拦住绕过下载阶段的远程/本地读取

    正文里的远程图片已由 convert_local_paths_worker 下载到 build/images，
    但原始 HTML/CSS 中的 url(http://...) 以及下载失败后留下的远程地址仍会
    被 WeasyPrint 抓取。这里按同一策略再校验一次：http(s) 仅公网，file:
    仅限仓库资源与构建目录，其余协议一律拒绝。

    allow_remote=False 对应 --no-remote-images：PDF 渲染同样不再发起任何
    远程请求。重定向一律关闭，避免 WeasyPrint 内部跟随 302 绕过本校验。
    """
    from weasyprint.urls import (
        URLFetchingError, URLFetcher, URLFetcherResponse)

    allowed = tuple(
        os.path.realpath(os.path.abspath(path)) for path in allowed_file_roots)

    class PdfURLFetcher(URLFetcher):
        def fetch(self, url, headers=None):
            parsed = urlparse(url)
            scheme = parsed.scheme.lower()
            if scheme in ('http', 'https'):
                if not allow_remote:
                    raise URLFetchingError('PDF 渲染已禁用远程资源')
                if validate_remote_image_url(url) is None:
                    raise URLFetchingError(
                        f'PDF 渲染拒绝访问非公网资源: {_redact_url(url)}')
                response = super().fetch(url, headers)
                body = response.read(REMOTE_IMAGE_MAX_BYTES + 1)
                response.close()
                if len(body) > REMOTE_IMAGE_MAX_BYTES:
                    raise URLFetchingError(
                        'PDF 渲染拒绝超过大小上限的远程资源')
                return URLFetcherResponse(
                    response.url, body, response.headers, response.status)
            if scheme == 'file':
                if parsed.netloc not in ('', 'localhost'):
                    raise URLFetchingError(
                        f'PDF 渲染拒绝远程文件地址: {_redact_url(url)}')
                path = os.path.realpath(
                    urllib.request.url2pathname(parsed.path))
                if not any(_is_within(root, path) for root in allowed):
                    raise URLFetchingError(
                        f'PDF 渲染拒绝允许范围之外的文件: {_redact_url(url)}')
            elif scheme != 'data':
                raise URLFetchingError(
                    f'PDF 渲染拒绝协议 {scheme}: {_redact_url(url)}')
            return super().fetch(url, headers)

    return PdfURLFetcher(timeout=REMOTE_IMAGE_TIMEOUT, allow_redirects=False)


class _AtomicWriteFile:
    """写入同目录临时文件，正常关闭后原子替换目标

    直接以写模式打开目标会在 Windows 上跟随预置符号链接（Windows 没有
    O_NOFOLLOW）并截断链接目标；临时文件 + os.replace 在 POSIX 与
    Windows 上都只替换目录项本身，不会写穿链接。写入失败时目标保持
    原样，临时文件在 finally 中清理。
    """

    def __init__(self, path, mode, encoding):
        self._path = path
        target_dir = os.path.dirname(os.path.abspath(path)) or os.curdir
        fd, self._tmp_path = tempfile.mkstemp(
            dir=target_dir, prefix='.mdconv-write-', suffix='.tmp')
        if 'b' in mode:
            self._file = os.fdopen(fd, mode)
        else:
            self._file = os.fdopen(fd, mode, encoding=encoding)

    def __enter__(self):
        return self

    def __getattr__(self, name):
        return getattr(self._file, name)

    def __exit__(self, exc_type, exc, tb):
        try:
            self._file.close()
            if exc_type is None:
                os.replace(self._tmp_path, self._path)
        finally:
            if os.path.lexists(self._tmp_path):
                try:
                    os.remove(self._tmp_path)
                except OSError:
                    pass


def _open_write(path, mode='w', encoding='utf-8'):  # NOSONAR: 输出路径来自 CLI，已由 _check_output_dir 校验
    """以最小权限写文件

    统一经临时文件 + 原子替换封装：路径由调用方生成（临时目录、构建目录
    或 images 目录），这里只负责权限与打开方式，避免静态扫描把路径拼接
    一律当成穿越，同时保证不会写穿预置的符号链接。
    """
    return _AtomicWriteFile(path, mode, encoding)


def _read_bytes(path):
    """以只读方式读取整个文件（统一经 os.open 封装，拒绝符号链接）"""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, 'rb') as f:
        return f.read()


def _write_bytes(path, data):
    """以最小权限写入二进制内容"""
    with _open_write(path, 'wb') as f:
        f.write(data)


def _latex_subprocess_env():
    r"""TeX 子进程环境：默认启用 kpathsea paranoid 模式，限制文件读写范围

    openin_any=p 禁止 \input 使用绝对路径与 ..，只允许临时目录与 TEXMF 树；
    调用方显式设置的环境变量优先，便于确实需要外挂宏包的场景。
    """
    env = os.environ.copy()
    # Windows 的环境变量名不区分大小写；POSIX 上 kpathsea 只认小写变量，
    # 因此大写 OPENIN_ANY 不能被当作已设置，否则 paranoid 默认值会被跳过。
    for name, value in (('openin_any', 'p'), ('openout_any', 'p')):
        if os.name == 'nt':
            present = any(key.lower() == name for key in env)
        else:
            present = name in env
        if not present:
            env[name] = value
    return env


def render_mathjax_to_svg(latex_code, output_path):
    """用 MathJax + Bun 把 LaTeX 公式渲染成自包含 SVG（可选后端）

    与 LaTeX 后端一致，先写临时文件再原子替换；MathJax 对未定义命令
    以非零码退出，调用方会保留公式原文。
    """
    renderer = find_mathjax_renderer()
    if renderer is None:
        raise RuntimeError(
            '未找到 MathJax 渲染器，请安装 bun 并在 tools/mathjax 执行 bun install')
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    # 每次渲染使用唯一临时文件（mkstemp 取得不可预测的名字）：同一公式的
    # 并发调用不会争抢相同路径；取得名字后删除预创建文件，交给渲染器写出
    render_dir = os.path.dirname(os.path.abspath(output_path))
    fd, tmp_output = tempfile.mkstemp(
        dir=render_dir, prefix='.mdconv-render-', suffix='.tmp')
    os.close(fd)
    os.remove(tmp_output)
    try:
        result = subprocess.run(
            ['bun', renderer, latex_code, tmp_output, 'display'],
            capture_output=True, timeout=120,
            creationflags=creation_flags
        )
        if (result.returncode != 0 or not os.path.exists(tmp_output)
                or os.path.getsize(tmp_output) == 0):
            message = (result.stderr or result.stdout).decode('utf-8', errors='replace')
            raise RuntimeError(f'MathJax 渲染失败: {message[:300]}')
        os.replace(tmp_output, output_path)
    finally:
        if os.path.exists(tmp_output):
            try:
                os.remove(tmp_output)
            except OSError:
                pass


def render_latex_to_svg(latex_code, output_path):
    """将 LaTeX 公式渲染为 SVG 图片（通过 xelatex → XDV → dvisvgm）

    通过先写临时文件再原子替换（os.replace），保证多进程并发渲染同一公式时
    不会产生读到半成品的竞态问题。
    """
    engine = find_latex_engine()
    if engine is None:
        raise RuntimeError("未找到 LaTeX 引擎，请安装 MiKTeX 或 TeX Live")

    if not find_dvisvgm():
        raise RuntimeError("未找到 dvisvgm，请确认 TeX 发行版完整安装")

    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in latex_code)
    if has_cjk and engine == 'pdflatex':
        raise RuntimeError("公式包含中文字符，但 xelatex/lualatex 不可用")

    # 仅在公式包含中文时加载 ctex，缩短无中文公式的编译时间
    packages = r'\usepackage{amsmath,amssymb,amsfonts}' + '\n'
    if engine in ('xelatex', 'lualatex'):
        if has_cjk:
            packages += r'\usepackage{ctex}' + '\n'
        template = (
            r'\documentclass[12pt]{article}' '\n'
            + packages +
            r'\begin{document}' '\n'
            r'\thispagestyle{empty}' '\n'
            r'\[' '\n'
            '%s' '\n'
            r'\]' '\n'
            r'\end{document}'
        )
    else:
        template = (
            r'\documentclass[12pt]{article}' '\n'
            + packages +
            r'\usepackage[T1]{fontenc}' '\n'
            r'\usepackage[utf8]{inputenc}' '\n'
            r'\begin{document}' '\n'
            r'\thispagestyle{empty}' '\n'
            r'\[' '\n'
            '%s' '\n'
            r'\]' '\n'
            r'\end{document}'
        )

    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    # 公式也可能来自不可信文档，用 kpathsea paranoid 模式限制 TeX 的文件读写
    tex_env = _latex_subprocess_env()
    # dvisvgm 先输出到唯一临时文件（mkstemp），成功后原子替换，避免
    # 同一公式的并发渲染争抢同一路径或读到半成品。dvisvgm 在部分平台
    # 拒绝覆盖已存在的输出文件（Windows error 87），故取得名字后先删除
    render_dir = os.path.dirname(os.path.abspath(output_path))
    fd, tmp_output = tempfile.mkstemp(
        dir=render_dir, prefix='.mdconv-render-', suffix='.tmp')
    os.close(fd)
    os.remove(tmp_output)
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            tex_path = os.path.join(tmpdir, 'formula.tex')

            with _open_write(tex_path, 'w', encoding='utf-8') as f:
                f.write(template % latex_code)

            if engine in ('xelatex', 'lualatex'):
                # xelatex/lualatex: 编译为 XDV（不生成 PDF），再由 dvisvgm 转 SVG
                xdv_path = os.path.join(tmpdir, 'formula.xdv')
                result = subprocess.run(
                    [engine, '-no-pdf', '-interaction=nonstopmode',
                     '-output-directory', '.', 'formula.tex'],
                    capture_output=True, timeout=120,
                    cwd=tmpdir, env=tex_env,
                    creationflags=creation_flags
                )
                if not os.path.exists(xdv_path):
                    stdout = result.stdout.decode('utf-8', errors='replace')
                    raise RuntimeError(f"{engine} 编译失败: {stdout[:500]}")

                svg_result = subprocess.run(
                    ['dvisvgm', '--no-fonts', '--exact', '-o', tmp_output, xdv_path],
                    capture_output=True, timeout=60,
                    cwd=render_dir,
                    creationflags=creation_flags
                )
                # mkstemp 预创建了空文件：必须同时确认 dvisvgm 成功且写出内容，
                # 否则空文件会被当作渲染结果发布并写入缓存
                if (svg_result.returncode != 0
                        or not os.path.exists(tmp_output)
                        or os.path.getsize(tmp_output) == 0):
                    stderr = svg_result.stderr.decode('utf-8', errors='replace')
                    raise RuntimeError(f"dvisvgm 转换失败: {stderr[:500]}")
            else:
                # pdflatex: 先编译为 DVI，再由 dvisvgm 转 SVG
                dvi_path = os.path.join(tmpdir, 'formula.dvi')
                result = subprocess.run(
                    ['latex', '-interaction=nonstopmode',
                     '-output-directory', '.', 'formula.tex'],
                    capture_output=True, timeout=120,
                    cwd=tmpdir, env=tex_env,
                    creationflags=creation_flags
                )
                if not os.path.exists(dvi_path):
                    stdout = result.stdout.decode('utf-8', errors='replace')
                    raise RuntimeError(f"latex 编译失败: {stdout[:500]}")

                svg_result = subprocess.run(
                    ['dvisvgm', '--no-fonts', '--exact', '-o', tmp_output, dvi_path],
                    capture_output=True, timeout=60,
                    cwd=render_dir,
                    creationflags=creation_flags
                )
                # 同 xelatex 分支：空文件不能当作成功输出
                if (svg_result.returncode != 0
                        or not os.path.exists(tmp_output)
                        or os.path.getsize(tmp_output) == 0):
                    stderr = svg_result.stderr.decode('utf-8', errors='replace')
                    raise RuntimeError(f"dvisvgm 转换失败: {stderr[:500]}")

        os.replace(tmp_output, output_path)
    finally:
        if os.path.exists(tmp_output):
            try:
                os.remove(tmp_output)
            except OSError:
                pass


@contextlib.contextmanager
def _cache_lock(cache_dir, timeout=30):
    """跨进程缓存锁：清理与写入互斥

    使用 OS 级文件锁（POSIX `flock` / Windows `msvcrt.locking`）：进程
    退出时由内核自动释放，因此不需要过期锁检测，也不会误删仍有效的锁。
    等待超时后 acquired=False，调用方应跳过缓存操作（宁可漏缓存，不删
    活动写入）。锁文件本身保留，不再删除（删除锁文件会重新引入竞态）。
    """
    path = os.path.join(cache_dir, '.mdconv-cache.lock')
    if os.path.islink(path):
        yield False
        return
    try:
        fd = os.open(
            path,
            os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0),
            0o600)
    except OSError:
        yield False
        return
    acquired = False
    deadline = time.time() + timeout
    try:
        if os.name == 'nt':
            import msvcrt
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except OSError:
                    if time.time() > deadline:
                        break
                    time.sleep(0.05)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.time() > deadline:
                        break
                    time.sleep(0.05)
        yield acquired
    finally:
        if acquired:
            try:
                if os.name == 'nt':
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass


def _cleanup_stale_cache_temps(cache_dir, max_age=3600):
    """清理被强杀进程遗留的缓存临时文件

    进程在 mkstemp 与 os.replace 之间被强制终止时，finally 不会执行，
    残留的 .mdconv-cache-*.tmp 会持续占用缓存卷。按修改时间清理超过
    max_age 秒的条目，避免删除仍在写入的文件；与写入共用缓存锁，不会
    删除其他进程正在写的临时文件；只在 main() 启动 worker 之前调用。
    """
    with _cache_lock(cache_dir) as acquired:
        if not acquired:
            return
        try:
            now = time.time()
            for name in os.listdir(cache_dir):
                if not (name.startswith('.mdconv-cache-')
                        and name.endswith('.tmp')):
                    continue
                path = os.path.join(cache_dir, name)
                try:
                    if now - os.path.getmtime(path) > max_age:
                        os.remove(path)
                except OSError:
                    pass
        except OSError:
            pass


def _read_cached_svg(path):
    """读取公式缓存条目：只接受普通文件，读取量严格受限

    O_NOFOLLOW（POSIX）拒绝符号链接；O_NONBLOCK 让无读端的 FIFO 立即返回
    而不是挂起；打开后用 fstat 复核类型，并把读取长度限制在允许值加 1
    字节（避免先 fstat 后文件被增大时读入超限数据）。Windows 没有
    O_NOFOLLOW，检查符号链接后仍存在极窄的替换窗口，缓存目录按本地
    信任边界处理。
    """
    # 拒绝「条目本身」是符号链接：realpath(path) 必须等于「解析后的
    # 缓存目录 + 文件名」。缓存目录本身允许是符号链接（操作者可通过
    # MDCONV_FORMULA_CACHE 指向挂载点/另一磁盘），这里只保证条目不是
    # 指向目录外的链接；POSIX 上 O_NOFOLLOW 继续覆盖检查与打开之间的
    # 替换窗口，Windows 的极窄窗口按本地信任边界处理。
    if os.path.islink(path):
        raise OSError(f'缓存条目是符号链接: {path}')
    parent_real = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    expected = os.path.join(parent_real, os.path.basename(path))
    if os.path.realpath(path) != expected:
        raise OSError(f'缓存条目不位于预期的缓存目录: {path}')
    flags = (os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
             | getattr(os, 'O_NONBLOCK', 0))
    fd = os.open(path, flags)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f'缓存条目不是普通文件: {path}')
        data = f.read(REMOTE_IMAGE_MAX_BYTES + 1)
        if len(data) > REMOTE_IMAGE_MAX_BYTES:
            raise OSError(
                f'缓存条目超过 {REMOTE_IMAGE_MAX_BYTES} 字节上限: {path}')
        return data


def _write_cached_svg(cached_path, source_path):
    """把渲染出的 SVG 流式写入缓存：唯一临时文件 + 原子替换

    tempfile.mkstemp 以 O_EXCL 创建唯一临时文件，不会打开缓存目录里
    预置的符号链接或 FIFO（二者都会让 _open_write 跟随/阻塞）；写入
    完成后 os.replace 原子替换缓存条目，并发读者不会看到半成品。
    流式复制把内存占用限制在单个分块内。

    先打开源文件再创建临时文件：源文件缺失时不会留下打开的临时
    文件描述符（Windows 上会导致临时文件无法删除）。
    """
    cache_dir = os.path.dirname(os.path.abspath(cached_path))
    with _cache_lock(cache_dir) as acquired:
        if not acquired:
            return
        src_flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
        src_fd = os.open(source_path, src_flags)
        with os.fdopen(src_fd, 'rb') as src:
            fd, tmp_path = tempfile.mkstemp(
                dir=cache_dir, prefix='.mdconv-cache-', suffix='.tmp')
            try:
                with os.fdopen(fd, 'wb') as dst:
                    written = 0
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > REMOTE_IMAGE_MAX_BYTES:
                            raise OSError(
                                f'公式 SVG 超过 '
                                f'{REMOTE_IMAGE_MAX_BYTES} 字节上限')
                        dst.write(chunk)
                os.replace(tmp_path, cached_path)
            finally:
                if os.path.lexists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass


def _write_bytes_atomic(path, data):
    """在目标目录创建唯一临时文件，写完后原子替换目标

    并发写入同一个公式图片时，读者只会看到旧的或新的完整文件，
    不会读到截断的中间状态。
    """
    target_dir = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(
        dir=target_dir, prefix='.mdconv-img-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.replace(tmp_path, path)
    finally:
        if os.path.lexists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def ensure_formula_svg(formula, images_dir, cache_dir=None, engine_policy=None):
    """渲染单个公式为 SVG（带持久缓存），成功返回文件名，失败返回 None

    缓存位于 cache_dir（缺省为 FORMULA_CACHE_DIR），重复构建无需重新渲染。
    缓存文件名带后端标记：LaTeX 沿用历史命名，MathJax 产物单独存放，
    避免切换后端（或后装 LaTeX）后读到另一后端的结果。

    cache_dir / engine_policy 由主进程显式传入：Linux 上 Python 3.14+
    默认 forkserver，worker 的环境在首次启动时即固化，不能再依赖
    运行过程中修改的环境变量。
    """
    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in formula)
    backend = select_formula_backend(has_cjk, engine_policy)
    if backend is None:
        if has_cjk and not find_latex_engine() and find_mathjax_renderer():
            print('  含中文的公式需要 LaTeX 引擎（MathJax 字体不含 CJK），已保留原文')
        return None

    h = hashlib.sha256(formula.encode('utf-8')).hexdigest()
    svg_name = f'formula_{h}.svg' if backend == 'latex' else f'formula_{backend}_{h}.svg'
    svg_path = os.path.join(images_dir, svg_name)

    if os.path.isfile(svg_path) and not os.path.islink(svg_path):
        return svg_name

    # 命中持久缓存则直接复用
    if cache_dir is None:
        cache_dir = FORMULA_CACHE_DIR
    # codeql[py/path-injection] 缓存目录由 MDCONV_FORMULA_CACHE 或默认值确定
    os.makedirs(cache_dir, exist_ok=True)
    # 缓存文件名带格式版本：旧版 mdconv 原地写 formula_<hash>.svg，
    # 新版读写 v2_formula_<hash>.svg，部署期间两种版本并存也不会
    # 交叉读到对方写了一半的条目（升级后旧缓存失效一次，重新渲染）
    cached_path = os.path.join(cache_dir, FORMULA_CACHE_FORMAT + '_' + svg_name)
    # codeql[py/path-injection] 缓存目录由 MDCONV_FORMULA_CACHE 或默认值确定
    # _read_cached_svg 内部用 O_NOFOLLOW/O_NONBLOCK 与 fstat 拒绝符号链接、
    # FIFO 和超限条目，避免缓存投毒或读取时挂起
    if os.path.lexists(cached_path):
        try:
            # 共享 images_dir 中同一公式可能被多个 worker 同时写入：
            # 用临时文件原子替换，避免读者拿到截断的图片
            _write_bytes_atomic(svg_path, _read_cached_svg(cached_path))
            return svg_name
        except OSError:
            pass

    try:
        if backend == 'latex':
            render_latex_to_svg(formula, svg_path)
        else:
            render_mathjax_to_svg(formula, svg_path)
        try:
            # 临时文件 + 原子替换：不打开缓存目标本身（FIFO 会阻塞、
            # 符号链接会写穿），并发读者也不会读到半成品
            # codeql[py/path-injection] 缓存目录由 MDCONV_FORMULA_CACHE 或默认值确定
            _write_cached_svg(cached_path, svg_path)
        except OSError:
            pass
        return svg_name
    except Exception as e:
        print(f"  公式渲染失败: {_safe_log_text(formula, 50)}... : "
              f"{_safe_log_text(e)}")
        return None


def preprocess_formulas(md_text, images_dir, cache_dir=None, engine_policy=None):
    """将 Markdown 中的 LaTeX 公式替换为 SVG 图片引用

    单个 Markdown 文件内的全部公式并发渲染（渲染器为子进程，线程池即可加速）。
    后端由 --formula-engine 决定：LaTeX 或 MathJax（Bun）。
    cache_dir / engine_policy 由主进程显式传入，见 ensure_formula_svg。
    """
    if select_formula_backend(policy=engine_policy) is None:
        return md_text

    code_blocks = []

    def save_code_block(match):
        code_blocks.append(match.group(0))
        return f'\x00CODEBLOCK{len(code_blocks) - 1}\x00'

    md_text = re.sub(r'```[\s\S]*?```', save_code_block, md_text)
    md_text = re.sub(r'`[^`]+`', save_code_block, md_text)

    # 先扫描收集全部唯一公式
    formulas = {}

    def collect_display(match):
        formula = match.group(1).strip()
        if formula:
            formulas.setdefault(formula, 'display')
        return match.group(0)

    def collect_inline(match):
        formula = match.group(1).strip()
        if formula and ('\\' in formula or '_' in formula or '^' in formula):
            formulas.setdefault(formula, 'inline')
        return match.group(0)

    md_text = re.sub(r'\$\$([\s\S]*?)\$\$', collect_display, md_text)
    md_text = re.sub(r'(?<!\$)\$(?!\$)([^\$\n]+?)\$(?!\$)', collect_inline, md_text)

    # 并发渲染（LaTeX 编译是子进程调用，线程池即可并行）
    if formulas:
        print(f"  开始渲染 {len(formulas)} 个公式（含缓存复用）...")
        with ThreadPoolExecutor(max_workers=min(4, len(formulas))) as executor:
            list(executor.map(
                lambda f: ensure_formula_svg(f, images_dir, cache_dir, engine_policy),
                formulas.keys()
            ))

    def replace_display(match):
        formula = match.group(1).strip()
        if not formula:
            return match.group(0)
        svg_name = ensure_formula_svg(formula, images_dir, cache_dir, engine_policy)
        if svg_name is None:
            return match.group(0)
        return f'\n<img src="images/{svg_name}" alt="formula" class="formula-display">\n'

    def replace_inline(match):
        formula = match.group(1).strip()
        if not formula:
            return match.group(0)
        if '\\' not in formula and '_' not in formula and '^' not in formula:
            return match.group(0)
        svg_name = ensure_formula_svg(formula, images_dir, cache_dir, engine_policy)
        if svg_name is None:
            return match.group(0)
        return f'<img src="images/{svg_name}" alt="formula" class="formula-inline">'

    md_text = re.sub(r'\$\$([\s\S]*?)\$\$', replace_display, md_text)
    md_text = re.sub(r'(?<!\$)\$(?!\$)([^\$\n]+?)\$(?!\$)', replace_inline, md_text)

    for i, code_block in enumerate(code_blocks):
        md_text = md_text.replace(f'\x00CODEBLOCK{i}\x00', code_block)

    return md_text


def _check_output_dir(build_dir, docdir=None):
    """拒绝会误删源文件或用户目录的输出目录

    prepare_build_dir 会先 rmtree 输出目录；-o 指向文档根目录、当前目录、
    用户主目录、文件系统根或文档目录的祖先时，清理会删除源文档或用户数据。
    """
    target = os.path.realpath(os.path.abspath(build_dir))
    drive, tail = os.path.splitdrive(target)
    if not tail.strip('\\/'):
        raise SystemExit(
            f'拒绝使用 {build_dir} 作为输出目录：这会清空文件系统根目录')
    home = os.path.expanduser('~')
    if home and home != '~' and _is_within(target, home):
        raise SystemExit(
            f'拒绝使用 {build_dir} 作为输出目录：'
            f'它会删除用户主目录 {home} 或其父目录')
    cwd = os.getcwd()
    if _is_within(target, cwd):
        raise SystemExit(
            f'拒绝使用 {build_dir} 作为输出目录：'
            f'它会删除当前目录 {cwd} 或其父目录')
    if docdir is not None:
        doc_real = os.path.realpath(os.path.abspath(docdir))
        if _is_within(target, doc_real) or _is_within(doc_real, target):
            raise SystemExit(
                f'拒绝使用 {build_dir} 作为输出目录：'
                f'它与文档目录 {docdir} 重叠')


def prepare_build_dir(build_dir: str) -> None:
    """准备构建目录，清理旧文件"""
    _check_output_dir(build_dir)
    # codeql[py/path-injection] 输出目录来自 CLI --output
    if os.path.exists(build_dir):
        # codeql[py/path-injection] 输出目录来自 CLI --output
        shutil.rmtree(build_dir)
    # codeql[py/path-injection] 输出目录来自 CLI --output
    os.makedirs(build_dir, exist_ok=True)
    global IMAGES_DIR
    IMAGES_DIR = os.path.join(build_dir, 'images')
    # codeql[py/path-injection] images 目录由 CLI 输出目录派生
    os.makedirs(IMAGES_DIR, exist_ok=True)


def read_markdown_file(filename: str) -> str:
    """读取 Markdown 文件内容"""
    with open(filename, 'r', encoding='utf-8') as f:
        return f.read()


def copy_single_image(args):
    """复制单个图片 - 用于多进程处理"""
    src_path, dst_path = args
    try:
        shutil.copy(src_path, dst_path)
        return True, src_path
    except Exception as e:
        return False, f"{_safe_log_text(src_path)}: {_safe_log_text(e)}"


def local_image_path(src, images_dir):
    """把 HTML img 的 src 解析为 images_dir 内的本地路径，越界返回 None

    src 只保留最后一段文件名（/ 与 \\ 都视为分隔符），因此文档中的 ..\\..\\
    之类穿越路径无法落到 images_dir 之外，防止导出时把任意本地文件读进
    生成结果（Word 嵌入图片）。'/'、'\\' 结尾或剩下 '.'、'..' 视为无效。
    """
    if not src:
        return None
    name = re.split(r'[/\\]', src)[-1]
    if not name or name in ('.', '..'):
        return None
    path = os.path.abspath(os.path.join(images_dir, name))
    # 单段文件名拼接后理应仍位于 images_dir 内，此检查为双保险
    if os.path.dirname(path) != os.path.abspath(images_dir):
        return None
    return path


def _guess_ext_from_content_type(content_type: str):
    """从 Content-Type 推断文件扩展名（带点），若失败返回空字符串"""
    if not content_type:
        return ''
    ctype = content_type.split(';', 1)[0].strip().lower()
    # 使用 mimetypes.guess_extension，某些 image/jpeg 会返回 '.jpe'，还可接受
    ext = mimetypes.guess_extension(ctype)
    if ext:
        return ext
    # 简单映射常见类型作为后备
    mapping = {
        'image/jpeg': '.jpg',
        'image/jpg': '.jpg',
        'image/png': '.png',
        'image/gif': '.gif',
        'image/svg+xml': '.svg',
        'image/webp': '.webp',
    }
    return mapping.get(ctype, '')


def convert_local_paths_worker(args):
    """处理本地图片路径和在线链接的图片 - 多进程工作函数
    该函数会：
      - 将本地资源的 src 调整为 images/<name> 并返回复制任务（主进程负责实际复制）
      - 对于 http/https 或 // 的在线图片，直接在此 worker 中下载到 images_dir，并将 src 修改为 images/<name>
    args: (html_content, docdir, images_dir[, rootdir[, remote_images]])
      - docdir 为当前 Markdown 文件所在目录；
      - rootdir 为文档根目录（可选，缺省为 docdir），用于将 .md 链接规范化为全书一致的锚点；
      - remote_images 为 False 时不下载远程图片，统一换成占位图（不可信文档场景）。
    返回：(html_content, copy_tasks)
    copy_tasks 中仅包含需要由主进程复制的本地文件对 (abs_path, dst_path)
    """
    html_content, docdir, images_dir, *rest = args
    rootdir = rest[0] if rest else docdir
    remote_images = rest[1] if len(rest) > 1 else True

    # 收集所有需要复制的图片任务（本地）
    copy_tasks = []

    def download_remote_image(url, dst_path):
        try:
            # 支持 protocol-relative URLs like //example.com/img.png
            if url.startswith('//'):
                url = 'https:' + url
            original_url = url
            # SSRF 防护：协议、目标主机与解析后的 IP 都要在允许范围内，
            # 重定向由 _SafeRedirectHandler 再次校验
            url = validate_remote_image_url(url)
            if url is None:
                return None, f'已拒绝非公网图片地址: {_redact_url(original_url)}'
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            opener = urllib.request.build_opener(_SafeRedirectHandler())
            with opener.open(req, timeout=REMOTE_IMAGE_TIMEOUT) as resp:
                # 连接后再核一次实际对端地址，缩小 DNS rebinding 的校验/连接窗口；
                # 配置了代理时对端是代理，跳过该检查（由代理侧负责边界）
                if (os.environ.get('MDCONV_ALLOW_PRIVATE_REMOTE') != '1'
                        and not urllib.request.getproxies()):
                    peer = _response_peer(resp)
                    if peer is None or not _is_public_ip(peer):
                        raise ValueError('无法确认远程图片连接为公网地址')
                chunks = []
                total = 0
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > REMOTE_IMAGE_MAX_BYTES:
                        raise ValueError(
                            f'远程图片超过 {REMOTE_IMAGE_MAX_BYTES} 字节上限')
                    chunks.append(chunk)
                data = b''.join(chunks)
                # 只接受真实图片：避免把内网接口的文本响应打包进 EPUB，
                # 也避免把任意二进制当作图片嵌入导出结果
                if sniff_image_media_type(data) is None:
                    raise ValueError('远程资源不是受支持的图片格式')
                content_type = resp.getheader('Content-Type')
                # 若 dst_path 没有扩展名，则尝试从 content_type 推断扩展
                base, ext = os.path.splitext(dst_path)
                if not ext:
                    guessed = _guess_ext_from_content_type(content_type)
                    if guessed:
                        dst_path = base + guessed
                # 确保目录存在
                os.makedirs(os.path.dirname(dst_path), exist_ok=True)
                with _open_write(dst_path, 'wb') as out_f:
                    out_f.write(data)
            return dst_path, None
        except Exception as e:
            return None, f"Download failed {_redact_url(url)}: {_safe_log_text(e)}"

    def process_src_match(match):
        original = match.group(0)  # e.g. src="..."/href="..."
        val = match.group(1)
        # 仅反转义 HTML 实体（&amp; 等），保留 percent-encoding：
        # unquote 后含中文的 URL 传给 urllib 会触发 UnicodeEncodeError
        html_val = html_unescape(val)
        parsed = urlparse(html_val)
        decoded = unquote(html_val)

        # 处理 src="..." 的情况（图片）
        if original.startswith('src="'):
            # 锚点/占位引用（如协议白名单替换后的 #harmful-link）不参与本地化
            if html_val.startswith('#'):
                return original
            # protocol-relative URL 开头的情况
            if html_val.startswith('//') or parsed.scheme in ('http', 'https'):
                # --no-remote-images：文档不可信时完全不发起外部请求
                if not remote_images:
                    return f'src="{REMOTE_IMAGE_PLACEHOLDER}"'
                # 在线图片 -> 下载到 images_dir
                url = html_val if not html_val.startswith('//') else 'https:' + html_val
                # 构造文件名：使用 url 的 basename（若不合法则哈希），保留扩展（或根据 content-type 推断）
                path_part = unquote(urlparse(url).path or '')
                base_name = os.path.basename(path_part)
                name, ext = os.path.splitext(base_name)
                url_hash = hashlib.sha256(url.encode('utf-8')).hexdigest()
                if not name or not re.match(r'^[A-Za-z0-9_\-]+$', name):
                    name = url_hash
                # 文件名带 URL 哈希前缀：同名路径（如 /chart?theme=dark 与
                # ?theme=light）不会互相覆盖；无扩展名的地址在下载前无法
                # 确定扩展，下载后按前缀找回
                prefix = url_hash[:16] + '_'
                new_name = f'{prefix}{name}{ext}'
                dst = os.path.join(images_dir, new_name)
                if not ext:
                    for existing in os.listdir(images_dir):
                        if existing.startswith(prefix):
                            return f'src="images/{existing}"'
                # 如果文件已存在就不重复下载
                if not os.path.exists(dst):
                    downloaded_path, err = download_remote_image(url, dst)
                    if err:
                        # 下载失败或地址被策略拒绝：换成占位图，不能保留原始
                        # URL——WeasyPrint 生成 PDF 时会再次抓取，绕过校验
                        print(err)
                        return f'src="{REMOTE_IMAGE_PLACEHOLDER}"'
                    else:
                        # 如果下载函数根据 content-type 改了扩展名，调整 new_name
                        new_name = os.path.basename(downloaded_path)
                        return f'src="images/{new_name}"'
                else:
                    return f'src="images/{os.path.basename(dst)}"'

            # 本地资源（相对或绝对本地路径）
            if not parsed.scheme:
                # 跳过已存在于 images 目录的公式图片
                if decoded.startswith('images/'):
                    basename = os.path.basename(decoded)
                    if os.path.exists(os.path.join(images_dir, basename)):
                        return original

                # 本地图片必须位于书籍根目录内：../ 可以跨章节取共享图片，
                # 但不能把宿主机上的文件复制进 build/images 并嵌入导出结果
                abs_path = resolve_image_within(rootdir, docdir, decoded)
                if abs_path is None:
                    print(f'  已拒绝文档目录之外的图片: '
                          f'{_safe_log_text(decoded, 200)}')
                    return f'src="{REMOTE_IMAGE_PLACEHOLDER}"'
                name, ext = os.path.splitext(os.path.basename(abs_path))
                if not re.match(r'^[A-Za-z0-9]+$', name):
                    name = hashlib.sha256(name.encode('utf-8')).hexdigest()
                # 以源文件绝对路径的 SHA-256 前缀命名，避免不同目录同名图片互相覆盖
                prefix = hashlib.sha256(abs_path.encode('utf-8')).hexdigest()[:16]
                new_name = f"{prefix}_{name}{ext}"
                dst = os.path.join(images_dir, new_name)

                # 记录需要复制的任务（主进程会并行复制）
                copy_tasks.append((abs_path, dst))
                return f'src="images/{new_name}"'

        # 处理 href="..." 的情况（处理本地 md 链接指向章节）
        if original.startswith('href="'):
            if not parsed.scheme:
                def md_anchor(link_path):
                    """将相对当前文件的 .md 路径规范化为相对文档根的锚点"""
                    target_abs = os.path.abspath(os.path.join(docdir, link_path))
                    rel = os.path.relpath(target_abs, os.path.abspath(rootdir))
                    return os.path.splitext(rel)[0].replace('\\', '/')

                if decoded.endswith('.md'):
                    return f'href="#{md_anchor(decoded)}"'
                if '.md#' in decoded:
                    # 跨文件标题锚点无法保证与标题 slug 一致，统一指向目标文件开头
                    return f'href="#{md_anchor(decoded.split("#")[0])}"'

        return original

    # 处理所有匹配（先 src，再 href，最后 srcset 候选）
    # 注意：用 callable 保证 match 对象传入
    html_content = re.sub(r'src="([^"]+)"', process_src_match, html_content)
    html_content = re.sub(r'href="([^"]+)"', process_src_match, html_content)

    # <picture><source srcset="..."> 的响应式图片同样需要本地化，
    # 否则 EPUB 里会留下远程资源引用（EPUBCheck RSC-006）
    def process_srcset_match(match):
        candidates = []
        for candidate in match.group(1).split(','):
            candidate = candidate.strip()
            if not candidate:
                continue
            bits = candidate.split(None, 1)
            replaced = process_src_match(
                re.match(r'src="([^"]+)"', f'src="{bits[0]}"'))
            url = replaced[5:-1] if replaced.startswith('src="') else bits[0]
            candidates.append(url + ((' ' + bits[1]) if len(bits) > 1 else ''))
        return f'srcset="{", ".join(candidates)}"'

    html_content = re.sub(r'srcset="([^"]+)"', process_srcset_match, html_content)

    return html_content, copy_tasks


class CustomRenderer(mistune.HTMLRenderer):
    """自定义 Markdown 渲染器"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 图表编号按章（即按文件）归零：每个文件创建独立的渲染器实例
        self._fig_no = 0

    def image(self, text, url, title=None):
        # 公式图片由 preprocess_formulas 阶段直接生成字符串，不经此处；
        # 无 alt 的装饰图保持原样。普通图片包成 <figure> 并按章编号，
        # figcaption 取图片的 alt 文本（图 N：alt），供交叉引用与打印
        if not text or text.startswith('formula'):
            return super().image(text, url, title)
        # url 走与 mistune 一致的协议白名单（javascript:/file: 会被替换为
        # #harmful-link），再按属性值转义：即使 URL 中含引号也不会闭合
        # src 属性；alt/title 同样交给 escape_attribute（其内部 unescape
        # 后 escape，实体不会被双重编码）
        safe_url = self.escape_attribute(self.sanitize_url(url))
        # alt 是渲染后的内联 HTML，图注只取纯文本并转义：alt 里的
        # <img onerror=...> 一类标记不会成为可执行内容
        plain_text = self.escape_attribute(striptags(text))
        title_attr = (f' title="{self.escape_attribute(title)}"'
                      if title else '')
        self._fig_no += 1
        fig_id = re.sub(r'[^\w]+', '-', f'fig-{text}')[:60].strip('-')
        return (f'<figure id="fig-{self._fig_no}-{fig_id}" class="figure-block">'
                f'<img src="{safe_url}" alt="{plain_text}"{title_attr}/>'
                f'<figcaption>图 {self._fig_no}：{plain_text}</figcaption></figure>')

    def heading(self, text, level, **attrs):
        # text 为内联渲染后的 HTML，先剥离标签再用纯文本生成锚点
        hid = attrs.get('id')
        if not hid:
            plain = re.sub(r'<[^>]+>', '', text)
            hid = re.sub(r'[^\w]+', '-', plain.lower()).strip('-') or 'heading'
        return f'<h{level+1} id="{hid}">{text}</h{level+1}>'

    def block_code(self, code, info=None):
        # shell 类代码块（含无语言标注的代码块）统一使用 BSD Shell 词法，
        # 支持行首 #/$ 提示符后的 BSD 命令词高亮；其他语言按其自身词法
        info = (info or '').strip().lower()
        shell_aliases = {'sh', 'shell', 'bash', 'console', 'terminal',
                         'freebsd', 'root', 'csh', 'tcsh', 'zsh', 'command'}
        if not info or info in shell_aliases:
            lexer = BsdShellLexer(stripall=False)
        else:
            try:
                lexer = get_lexer_by_name(info, stripall=False)
            except Exception:
                lexer = get_lexer_by_name('text', stripall=False)
        fmt = pygments_html_formatter.HtmlFormatter()
        return highlight(code, lexer, fmt)

    def strikethrough(self, text):
        return f'<del>{text}</del>'

    def list_item(self, text):
        m = re.match(r'^\s*\[([ xX])\]\s+', text)
        if m:
            chk = 'checked' if m.group(1).lower()=='x' else ''
            content = text[m.end():]
            return f'<li><input type="checkbox" disabled {chk}> {content}</li>'
        return super().list_item(text)


def process_single_markdown_file(args):
    """处理单个 Markdown 文件 - 用于多进程处理"""
    file_info, docdir, images_dir, formulas_enabled, *rest = args
    # 缓存目录与后端策略由主进程随任务传入（forkserver 下环境变量可能过期）
    cache_dir = rest[0] if len(rest) > 0 else None
    engine_policy = rest[1] if len(rest) > 1 else None
    remote_images = rest[2] if len(rest) > 2 else True

    if file_info.startswith('rawchaptertext:'):
        title = file_info.split(':', 1)[1]
        aid = re.sub(r'[^\w]+', '-', title.lower()).strip('-')
        # 章节标题直接携带 id，便于 PDF/EPUB 中从目录页跳转
        return f'<h1 id="{aid}">{title}</h1>\n', []

    # SUMMARY.md 的条目同样可能含 ../ 或绝对路径，必须收敛在文档目录内
    path = resolve_within(docdir, file_info)
    if path is None:
        return ('<!-- Warning: 章节路径越界，已跳过: '
                f'{html_escape(file_info)} -->\n', [])
    if not os.path.exists(path):
        return f'<!-- Warning: {html_escape(path)} 不存在，已跳过 -->\n', []

    anchor = os.path.splitext(file_info)[0]
    md_content = read_markdown_file(path)

    # 预处理 LaTeX 公式（渲染为 SVG 图片并替换为 <img> 标签）
    if formulas_enabled:
        md_content = preprocess_formulas(md_content, images_dir,
                                         cache_dir, engine_policy)

    # 创建独立的渲染器实例
    renderer = CustomRenderer(escape=False)
    md = mistune.create_markdown(renderer=renderer, plugins=['table', 'strikethrough', 'footnotes'])
    html_content = md(md_content)

    # 转换本地路径并收集图片任务（并在 worker 内下载在线图片）
    html_content, copy_tasks = convert_local_paths_worker(
        (html_content, os.path.dirname(path), images_dir, docdir,
         remote_images))

    return f'<a id="{anchor}"></a>\n{html_content}\n', copy_tasks


def dedupe_heading_ids(html_text: str) -> str:
    """为重复出现的 id 添加数字后缀（首个保留原名），消除跨文件锚点冲突

    指向原名的内部链接会跳到首次出现处，与浏览器对重复 id 的行为一致。
    """
    soup = BeautifulSoup(html_text, 'html.parser')
    seen = {}
    for el in soup.find_all(attrs={'id': True}):
        old = el.get('id')
        n = seen.get(old, 0)
        seen[old] = n + 1
        if n:
            el['id'] = f'{old}-{n}'
    return str(soup)


def normalize_figure_blocks(html_text: str) -> str:
    """修正 <figure> 与 <p> 的嵌套关系

    mistune 会把独占一段的图片包进 <p>，但 <figure> 是块级元素，嵌在 <p>
    内违反 HTML 内容模型（EPUBCheck 报 RSC-005，浏览器也会提前闭合段落）。
    独占一段的图片脱去外层 <p>；带链接的图片（``[![alt](img)](url)``）把
    <a> 收紧到图片本身、图注留在链接外；夹在文字中间的图片退回普通
    <img>——行内图片本就不应编号成图注。
    """
    soup = BeautifulSoup(html_text, 'html.parser')

    def meaningful(nodes):
        return [c for c in nodes
                if not (isinstance(c, str) and not c.strip())]

    for p in soup.find_all('p'):
        figs = p.find_all('figure')
        if not figs:
            continue
        nodes = meaningful(p.contents)
        if len(nodes) == 1 and getattr(nodes[0], 'name', None) == 'figure':
            fig = nodes[0]
            fig.extract()
            p.replace_with(fig)
            continue
        if (len(nodes) == 1 and getattr(nodes[0], 'name', None) == 'a'
                and len(meaningful(nodes[0].contents)) == 1
                and len(figs) == 1):
            # [![alt](img)](url)：<p><a><figure>…</figure></a></p>
            link = nodes[0]
            fig = figs[0]
            img = fig.find('img')
            if img is not None:
                img.extract()
                link.clear()
                link.append(img)
                fig.insert(0, link)
                fig.extract()
                p.replace_with(fig)
                continue
        for fig in figs:
            img = fig.find('img')
            if img is not None:
                fig.replace_with(img)
            else:
                fig.decompose()
    return str(soup)


def combine_markdown_to_html_parallel(docdir: str, files: list, out_html: str,
                                      max_workers=None, formulas_enabled=True,
                                      remote_images=True):
    """合并多个 Markdown 为单个 HTML - 多进程版本"""
    if max_workers is None:
        max_workers = min(16, multiprocessing.cpu_count())

    print(f"开始并行处理 {len(files)} 个 Markdown 文件...")

    # 准备任务
    # 缓存目录与公式后端在主进程确定一次，随任务传给 worker：
    # Linux 上 Python 3.14+ 的 forkserver 不会继承之后修改的环境变量
    cache_dir = FORMULA_CACHE_DIR
    engine_policy = os.environ.get('MDCONV_FORMULA_ENGINE') or 'auto'
    tasks = [(file_info, docdir, IMAGES_DIR, formulas_enabled,
              cache_dir, engine_policy, remote_images) for file_info in files]

    combined_parts = [None] * len(files)
    all_copy_tasks = []

    with ProcessPoolExecutor(max_workers=max_workers) as executor:
        # 提交所有任务
        future_to_index = {
            executor.submit(process_single_markdown_file, task): i
            for i, task in enumerate(tasks)
        }

        # 收集结果
        for future in as_completed(future_to_index):
            index = future_to_index[future]
            try:
                html_content, copy_tasks = future.result()
                combined_parts[index] = html_content
                all_copy_tasks.extend(copy_tasks)

                file_info = files[index]
                if file_info.startswith('rawchaptertext:'):
                    title = file_info.split(':', 1)[1]
                    print(f"[{len([x for x in combined_parts if x is not None])}/{len(files)}] 已处理章节: {title}")
                else:
                    print(f"[{len([x for x in combined_parts if x is not None])}/{len(files)}] 已处理文件: {file_info}")
            except Exception as exc:
                current_count = len([x for x in combined_parts if x is not None])
                file_info = files[index]
                print(f"{current_count}/{len(files)}] 处理文件 {file_info} 时出错: {exc}")
                combined_parts[index] = (
                    f'<!-- Error processing {html_escape(file_info)}: '
                    f'{html_escape(str(exc))} -->\n')

    # 并行复制本地图片
    if all_copy_tasks:
        # 去重复制任务
        unique_copy_tasks = list(set(all_copy_tasks))
        print(f"开始并行复制 {len(unique_copy_tasks)} 个图片文件...")

        with ProcessPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(copy_single_image, task): task for task in unique_copy_tasks}

            success_count = 0
            for future in as_completed(futures):
                success, result = future.result()
                if success:
                    success_count += 1
                else:
                    print(f"复制失败: {result}")

            print(f"图片复制完成: {success_count}/{len(unique_copy_tasks)} 成功")

    # 按原始顺序组合结果
    combined = ''.join(combined_parts)

    # 全局去重 id，消除跨文件同名标题的锚点冲突
    combined = dedupe_heading_ids(combined)
    # 修正图片块：<figure> 不能嵌在 <p> 内（EPUBCheck RSC-005）
    combined = normalize_figure_blocks(combined)

    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    with _open_write(out_html, 'w', encoding='utf-8') as wf:
        wf.write(combined)
    print(f'Combined HTML saved to {out_html}')


def strip_epub_css(css: str) -> str:
    """剥离阅读器不支持的打印专用 CSS。

    @page 块（含嵌套的 margin box 规则）属于 CSS Paged Media，EPUB 阅读
    器的解析器不识别，EPUBCheck 会报 CSS-008；bookmark-* 与 page 属性同
    为排版引擎专用。@font-face 的 ../fonts/ 相对路径保持不变——与 EPUB
    内 css/main.css 的位置一致。
    """
    # codeql[py/polynomial-redos] CSS 来自仓库内 start.html 而非外部输入，
    # 回溯上界为输入长度平方，不构成可利用的 ReDoS
    css = re.sub(r'@page[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}\s*', '', css)
    # codeql[py/polynomial-redos] 字符类 [^;{}] 与分隔符 ; 无歧义切分，线性回溯
    css = re.sub(r'\bbookmark-level:\s*[^;{}]+;\s*', '', css)
    css = re.sub(r'\bpage:\s*[\w-]+;\s*', '', css)
    return css


def sniff_image_media_type(data: bytes):
    """按文件头判断图片的真实媒体类型

    扩展名可能撒谎（例如 png 后缀里其实是 JPEG），此时 OPF 里按扩展名
    写 media-type 会被 EPUBCheck 判为 OPF-029。
    """
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    head = data[:512].lstrip().lower()
    if head.startswith(b'<?xml') or head.startswith(b'<svg') or b'<svg' in head:
        return 'image/svg+xml'
    return None


def sanitize_svg_ids(data: bytes) -> bytes:
    """修正 SVG 中不合法的 id（如 "paint0_linear_428:227"）

    XML 的 id 不允许冒号，绘图工具常把图层号写进 id，EPUBCheck 会报
    RSC-005。改名时同步更新 url(#id) 与 href="#id" 引用，图形本身不变。
    """
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return data
    renaming = {}
    for old in set(re.findall(r'\bid="([^"]+)"', text)):
        if re.match(r'^[A-Za-z_][\w.\-]*$', old):
            continue
        new = re.sub(r'[^\w.\-]', '_', old)
        if not re.match(r'^[A-Za-z_]', new):
            new = '_' + new
        renaming[old] = new
    if not renaming:
        return data
    for old, new in renaming.items():
        text = text.replace(f'id="{old}"', f'id="{new}"')
        text = text.replace(f'url(#{old})', f'url(#{new})')
        text = text.replace(f'href="#{old}"', f'href="#{new}"')
    return text.encode('utf-8')


def sanitize_epub_chapter_html(html_text: str, image_renames=None) -> str:
    """移除 EPUB 内不允许的远程资源引用，并修正图片引用

    EPUB 要求资源全部位于容器内（EPUBCheck RSC-006）。下载失败或被策略
    拒绝的远程图片在 mdconv 阶段已换成透明占位图，这里按同一个 data URI
    识别并改成文字占位，读者能看出缺图而不是以为排版出错；仍指向远程的
    <source> 直接移除（<picture> 回退到 <img>）。

    image_renames 为 {原文件名: 新文件名}，用于扩展名与实际格式不符的
    图片（打包时改名为正确扩展名，避免 PKG-022）；<source> 缺 type 时
    按扩展名补上（避免 OPF-013）。
    """
    if image_renames:
        for old, new in image_renames.items():
            html_text = html_text.replace(f'src="images/{old}"',
                                          f'src="images/{new}"')
            html_text = html_text.replace(f'srcset="images/{old}"',
                                          f'srcset="images/{new}"')

    html_text = re.sub(
        r'<source\b[^>]*\bsrcset="\s*(?:https?:)?//[^"]*"[^>]*/?>',
        '', html_text)

    mime_by_ext = {'png': 'image/png', 'jpg': 'image/jpeg',
                   'jpeg': 'image/jpeg', 'gif': 'image/gif',
                   'webp': 'image/webp', 'svg': 'image/svg+xml'}

    def add_source_type(match):
        tag = match.group(0)
        if re.search(r'\btype="[^"]+"', tag):
            return tag
        srcset = re.search(r'\bsrcset="([^"]+)"', tag)
        if not srcset:
            return tag
        first = html_unescape(srcset.group(1)).split(',')[0].split()
        if not first:
            return tag
        ext = os.path.splitext(urlparse(first[0]).path)[1].lower().lstrip('.')
        mime = mime_by_ext.get(ext)
        if not mime:
            return tag
        return f'<source type="{mime}"' + tag[len('<source'):]

    html_text = re.sub(r'<source\b[^>]*>', add_source_type, html_text)

    def repl(match):
        tag = match.group(0)
        src = re.search(r'\bsrc="([^"]*)"', tag)
        if not src:
            return tag
        src_val = html_unescape(src.group(1))
        is_remote = re.match(r'^(?:https?:)?//', src_val)
        is_placeholder = src_val == REMOTE_IMAGE_PLACEHOLDER
        if not is_remote and not is_placeholder:
            return tag
        alt = re.search(r'\balt="([^"]*)"', tag)
        label = html_unescape(alt.group(1)) if alt else '图片'
        return f'<span class="remote-image">［{label}：在线图片未能打包］</span>'

    return re.sub(r'<img\b[^>]*>', repl, html_text)


def generate_epub_with_ebooklib(html_file: str, start_html: str, output_epub: str,
                                title='My Book', author=None, language='zh-CN'):
    """使用 EbookLib 从 HTML 生成 EPUB，包含 start.html 的内嵌样式与 CSS

    - 元数据（标题/作者/语言）由调用方传入；
    - 如果存在 images/book-logo.png，会将其作为封面（EPUB 规范 meta 方式），
      并在目录/顺序中把封面页放在第一位；
    - 目录按 H1 章 / H2 节建立两级层级；
    - 正文中的内部链接（href="#id"）会重映射到目标章节文件，
      保证在 EPUB 阅读器中可以点击跳转。
    """
    # 读取合并后的内容
    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    with open(html_file, 'r', encoding='utf-8') as f:
        soup = BeautifulSoup(f, 'html.parser')

    book = epub.EpubBook()
    book.set_identifier(
        'mdconv-' + hashlib.md5(
            ((title or '') + (author or '')).encode('utf-8'),
            usedforsecurity=False).hexdigest()[:16]
    )
    book.set_title(title)
    book.set_language(language)
    if author:
        book.add_author(author)

    # 添加 CSS：start.html 引用的外部样式表 + 内嵌 <style> 规则
    css_items = []
    css_rules = []
    with open(start_html, 'r', encoding='utf-8') as f:
        start_soup = BeautifulSoup(f, 'html.parser')
    for link in start_soup.find_all('link', rel='stylesheet'):
        href = link.get('href')
        css_path = os.path.join(os.path.dirname(start_html), href)
        if os.path.exists(css_path):
            with open(css_path, 'r', encoding='utf-8', errors='replace') as cssf:
                css_rules.append(cssf.read())

    for style_tag in start_soup.find_all('style'):
        if style_tag.string:
            css_rules.append(style_tag.string)

    if css_rules:
        css_content = strip_epub_css('\n\n'.join(css_rules))
        css_item = epub.EpubItem(
            uid='main-css',
            # EPUB 内部路径必须用正斜杠：os.path.join 在 Windows 上会产出
            # css\main.css，EPUBCheck 判为非法 URL（RSC-020）
            file_name=f'{CSS_DIR}/main.css',
            media_type='text/css',
            content=css_content.encode('utf-8')
        )
        book.add_item(css_item)
        css_items.append(css_item)

    # 添加霞鹜文楷 GB 版字体（国标字形的屏幕阅读版 / 等宽屏幕版），供阅读器嵌入渲染
    # start.html 的 @font-face 以 ../fonts/ 引用，与 EPUB 内 css/main.css 的相对路径一致
    fonts_dir = os.path.join(os.path.dirname(start_html), 'fonts')
    if os.path.isdir(fonts_dir):
        for fname in sorted(os.listdir(fonts_dir)):
            if not fname.lower().endswith(('.ttf', '.otf')):
                continue
            with open(os.path.join(fonts_dir, fname), 'rb') as ff:
                font_item = epub.EpubItem(
                    uid='font-' + hashlib.sha256(fname.encode('utf-8')).hexdigest()[:16],
                    file_name=f'fonts/{fname}',
                    media_type='font/ttf' if fname.lower().endswith('.ttf') else 'font/otf',
                    content=ff.read()
                )
                book.add_item(font_item)

    # 添加图片资源
    images_dir = os.path.join(os.path.dirname(html_file), 'images')
    cover_img_item = None
    # 扩展名与实际格式不符的图片在 EPUB 内改名（PKG-022），并记录映射
    # 以便同步改写章节里的 src/srcset
    ext_by_type = {'image/png': '.png', 'image/jpeg': '.jpg',
                   'image/gif': '.gif', 'image/webp': '.webp',
                   'image/svg+xml': '.svg'}
    image_renames = {}
    # codeql[py/path-injection] images 目录由 CLI 输出目录派生
    if os.path.exists(images_dir):
        # codeql[py/path-injection] images 目录由 CLI 输出目录派生
        for img_name in os.listdir(images_dir):
            img_path = os.path.join(images_dir, img_name)
            if img_name.lower().endswith('.svg'):
                media_type = 'image/svg+xml'
            elif img_name.lower().endswith(('.png',)):
                media_type = 'image/png'
            elif img_name.lower().endswith(('.jpg', '.jpeg')):
                media_type = 'image/jpeg'
            elif img_name.lower().endswith(('.gif',)):
                media_type = 'image/gif'
            elif img_name.lower().endswith(('.webp',)):
                media_type = 'image/webp'
            else:
                media_type = 'application/octet-stream'
            # codeql[py/path-injection] images 目录由 CLI 输出目录派生
            with open(img_path, 'rb') as img_file:
                img_content = img_file.read()
            # 以文件头为准校正媒体类型（扩展名与实际格式可能不符）
            sniffed = sniff_image_media_type(img_content)
            if sniffed:
                media_type = sniffed
            if media_type == 'image/svg+xml':
                # 第三方 SVG 的 id 可能含冒号等非法字符，仅修 EPUB 副本
                img_content = sanitize_svg_ids(img_content)
            epub_name = img_name
            base, cur_ext = os.path.splitext(img_name)
            want_ext = ext_by_type.get(media_type)
            if want_ext and cur_ext.lower() != want_ext:
                epub_name = base + want_ext
                # codeql[py/path-injection] images 目录由 CLI 输出目录派生
                if os.path.exists(os.path.join(images_dir, epub_name)):
                    suffix = hashlib.sha256(img_name.encode('utf-8')).hexdigest()[:12]
                    epub_name = f'{base}-{suffix}{want_ext}'
                image_renames[img_name] = epub_name
            # EPUB 的 id 需符合 NCName，使用 SHA-256 生成安全 uid
            img_uid = 'img-' + hashlib.sha256(img_name.encode('utf-8')).hexdigest()[:16]
            img_item = epub.EpubItem(
                uid=img_uid,
                file_name=f'images/{epub_name}',
                media_type=media_type,
                content=img_content
            )
            book.add_item(img_item)

            # 记录是否为封面（文件名 book-logo.png）
            if img_name.lower() == 'book-logo.png':
                cover_img_item = img_item

    # 按 H1/H2 拆分章节，收集 header 前面的锚点 <a id>（避免文件级锚点丢失）
    headers = soup.find_all(['h1', 'h2'])
    # 文件级锚点 <a id> 应归属其后的章节，先标记避免被上一章重复收集
    pre_anchor_set = set()
    for header in headers:
        for prev in header.previous_siblings:
            if isinstance(prev, NavigableString) and not prev.strip():
                continue
            if getattr(prev, 'name', None) == 'a' and prev.get('id'):
                pre_anchor_set.add(id(prev))
            else:
                break

    chapter_records = []
    for idx, header in enumerate(headers):
        level = 1 if header.name == 'h1' else 2
        chap = epub.EpubHtml(
            title=header.get_text(),
            file_name=f'chap_{idx+1}.xhtml',
            lang=language
        )
        pre_anchors = []
        for prev in header.previous_siblings:
            if isinstance(prev, NavigableString) and not prev.strip():
                continue
            if getattr(prev, 'name', None) == 'a' and prev.get('id'):
                pre_anchors.append(prev)
            else:
                break
        content_nodes = list(reversed(pre_anchors)) + [header]
        for sib in header.next_siblings:
            if getattr(sib, 'name', None) in ['h1', 'h2']:
                break
            if id(sib) in pre_anchor_set:
                continue
            content_nodes.append(sib)
        chapter_records.append([chap, level, content_nodes])

    # 收集每章包含的 id，建立 id -> 章节文件名映射
    # 章节开头的文件级锚点（pre-anchor）优先归属到目标章节
    id_map = {}
    for chap, _, content_nodes in chapter_records:
        for node in content_nodes:
            if isinstance(node, Tag) and node.name == 'a' and node.get('id'):
                id_map[node['id']] = chap.file_name
            else:
                break
        for node in content_nodes:
            if isinstance(node, Tag):
                if node.get('id'):
                    id_map.setdefault(node['id'], chap.file_name)
                for el in node.find_all(attrs={'id': True}):
                    id_map.setdefault(el['id'], chap.file_name)

    # 跨章节链接重映射，使 EPUB 内部链接可点击
    for chap, level, content_nodes in chapter_records:
        for node in content_nodes:
            if not isinstance(node, Tag):
                continue
            anchors = node.find_all('a', attrs={'href': True})
            if node.name == 'a' and node.get('href'):
                anchors.append(node)
            for a in anchors:
                href = a.get('href', '')
                if href.startswith('#'):
                    target = href[1:]
                    dest = id_map.get(target)
                    if dest and dest != chap.file_name:
                        a['href'] = f'{dest}#{target}'
        chap.content = sanitize_epub_chapter_html(
            ''.join(str(n) for n in content_nodes), image_renames)
        for css in css_items:
            chap.add_link(href=css.file_name, rel='stylesheet', type='text/css')
        book.add_item(chap)

    # 封面：通过 EPUB 规范 meta 标记封面图片，并创建独立的封面页章节
    cover_chapter = None
    if cover_img_item is not None:
        book.add_metadata(None, 'meta', '', others={'name': 'cover', 'content': cover_img_item.id})
        cover_chapter = epub.EpubHtml(title='Cover', file_name='cover.xhtml', lang=language)
        cover_chapter.content = (f'<div class="cover"><img src="{cover_img_item.file_name}"'
                                 ' alt="Cover"/></div>')
        for css in css_items:
            cover_chapter.add_link(href=css.file_name, rel='stylesheet', type='text/css')
        book.add_item(cover_chapter)

    # 定义目录：封面在前，H1 章为一级、H2 节挂在其下
    toc_list = []
    if cover_chapter is not None:
        toc_list.append(cover_chapter)
    current_h1 = None
    for chap, level, _ in chapter_records:
        if level == 1:
            current_h1 = (chap, [])
            toc_list.append(current_h1)
        elif current_h1 is not None:
            current_h1[1].append(chap)
        else:
            toc_list.append(chap)

    book.toc = tuple(toc_list)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())

    # spine: 保持 nav 在前，随后封面（如果有）和章节
    spine_list = ['nav']
    if cover_chapter is not None:
        spine_list.append(cover_chapter)
    spine_list.extend(chap for chap, _, _ in chapter_records)
    book.spine = spine_list

    epub.write_epub(output_epub, book, {})
    print(f'EPUB generated via EbookLib: {output_epub}')


def generate_docx_with_pydocx(html_file: str, output_docx: str,
                              title=None, author=None, language='zh-CN'):
    """使用 python-docx 从合并 HTML 生成 Word 文档

    标题映射为 Word 内置样式（便于生成目录域）、代码块统一为等宽底纹段落、
    表格/图片/列表/引用按原文结构转换；正文与标题均声明霞鹜文楷屏幕版字体。
    """
    from docx import Document
    from docx.shared import Pt, Cm, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    DOCX_BODY_FONT = 'LXGW WenKai GB Screen'
    DOCX_MONO_FONT = 'LXGW WenKai Mono GB Screen'

    doc = Document()

    # 页面设置为 A4
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21.0), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(2.54)
    section.left_margin = section.right_margin = Cm(2.3)

    def apply_cjk_font(style, font_name):
        """为样式同时设置西文与中文字体（Word 需要 w:eastAsia）"""
        style.font.name = font_name
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find(qn('w:rFonts'))
        if rfonts is None:
            rfonts = OxmlElement('w:rFonts')
            rpr.append(rfonts)
        rfonts.set(qn('w:eastAsia'), font_name)

    normal = doc.styles['Normal']
    apply_cjk_font(normal, DOCX_BODY_FONT)
    normal.font.size = Pt(11)
    for i, size in [(1, 20), (2, 16), (3, 13), (4, 12)]:
        hstyle = doc.styles[f'Heading {i}']
        apply_cjk_font(hstyle, DOCX_BODY_FONT)
        hstyle.font.size = Pt(size)
        hstyle.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)

    if title:
        doc.core_properties.title = title
    if author:
        doc.core_properties.author = author
    doc.core_properties.language = language

    # 读取合并后的内容
    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    with open(html_file, 'r', encoding='utf-8') as f:
        soup = BeautifulSoup(f, 'html.parser')

    images_dir = os.path.join(os.path.dirname(html_file), 'images')

    def set_paragraph_shading(paragraph, fill):
        """为段落添加底纹（用于代码块）"""
        ppr = paragraph._p.get_or_add_pPr()
        shd = OxmlElement('w:shd')
        shd.set(qn('w:val'), 'clear')
        shd.set(qn('w:fill'), fill)
        ppr.append(shd)

    def add_inline_runs(paragraph, node, bold=False, italic=False, mono=False):
        """递归将行内内容写入段落，保留粗体/斜体/行内代码"""
        if isinstance(node, NavigableString):
            run = paragraph.add_run(str(node))
            run.bold, run.italic = bold, italic
            if mono:
                run.font.name = DOCX_MONO_FONT
                rpr = run._element.get_or_add_rPr()
                rfonts = rpr.find(qn('w:rFonts'))
                if rfonts is None:
                    rfonts = OxmlElement('w:rFonts')
                    rpr.append(rfonts)
                rfonts.set(qn('w:eastAsia'), DOCX_MONO_FONT)
            return
        for child in node.children:
            if isinstance(child, NavigableString):
                run = paragraph.add_run(str(child))
                run.bold, run.italic = bold, italic
                if mono:
                    run.font.name = DOCX_MONO_FONT
                    rpr = run._element.get_or_add_rPr()
                    rfonts = rpr.find(qn('w:rFonts'))
                    if rfonts is None:
                        rfonts = OxmlElement('w:rFonts')
                        rpr.append(rfonts)
                    rfonts.set(qn('w:eastAsia'), DOCX_MONO_FONT)
                continue
            name = getattr(child, 'name', None)
            if name in ('strong', 'b'):
                add_inline_runs(paragraph, child, True, italic, mono)
            elif name in ('em', 'i'):
                add_inline_runs(paragraph, child, bold, True, mono)
            elif name == 'code':
                add_inline_runs(paragraph, child, bold, italic, True)
            elif name == 'br':
                paragraph.add_run().add_break()
            elif name == 'img':
                add_docx_image(paragraph, child)
            else:
                add_inline_runs(paragraph, child, bold, italic, mono)

    def add_docx_image(paragraph, img_tag):
        src = img_tag.get('src', '')
        path = local_image_path(src, images_dir)
        # codeql[py/path-injection] 已由 local_image_path 限定在 images_dir 内
        if path is None or not os.path.isfile(path):
            return
        run = paragraph.add_run()
        try:
            # 图片宽度限制在正文宽度内（A4 去页边距约 16.4cm）
            run.add_picture(path, width=Cm(12))
        except Exception as e:
            print(f'  Word 导出跳过图片 {_safe_log_text(src)}: '
                  f'{_safe_log_text(e)}')

    # 封面页
    cover = soup.find('div', class_='cover-page')
    if cover is not None:
        img = cover.find('img')
        if img is not None:
            src = img.get('src', '')
            path = local_image_path(src, images_dir)
            # codeql[py/path-injection] 已由 local_image_path 限定在 images_dir 内
            if path is not None and os.path.isfile(path):
                doc.add_picture(path, width=Cm(12))
                doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        doc.add_page_break()

    # 目录：插入 Word 目录域（打开文档后按 F9 更新域即可生成可点击目录）；
    # PDF 的目录由侧边栏书签承担、EPUB 由 nav 承担，正文不再排版目录页
    p = doc.add_paragraph()
    fld = OxmlElement('w:fldSimple')
    fld.set(qn('w:instr'), r' TOC \o "1-3" \h \z \u ')
    run = OxmlElement('w:r')
    t = OxmlElement('w:t')
    t.text = '（在 Word 中选中此处后按 F9 更新域，即可生成目录）'
    run.append(t)
    fld.append(run)
    p._p.append(fld)
    doc.add_page_break()

    heading_level = {'h1': 1, 'h2': 2, 'h3': 3, 'h4': 4, 'h5': 5, 'h6': 5}

    def walk(node):
        """遍历 body 子节点，转换为 Word 元素"""
        if not isinstance(node, Tag):
            return
        for child in node.children:
            name = getattr(child, 'name', None)
            if name is None:
                text = str(child).strip()
                if text:
                    doc.add_paragraph(text)
                continue
            if name in heading_level:
                p = doc.add_heading('', level=heading_level[name])
                add_inline_runs(p, child)
            elif name == 'p':
                p = doc.add_paragraph()
                p.paragraph_format.first_line_indent = Cm(0.74)
                add_inline_runs(p, child)
            elif name in ('ul', 'ol'):
                walk_list(child, style='List Bullet' if name == 'ul' else 'List Number', depth=1)
            elif name == 'table':
                walk_table(child)
            elif name == 'pre':
                walk_pre(child)
            elif name == 'blockquote':
                walk_blockquote(child)
            elif name == 'div':
                # figure-container 等：直接递归处理内容
                if child.find('img'):
                    for img in child.find_all('img'):
                        p = doc.add_paragraph()
                        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        add_docx_image(p, img)
                else:
                    walk(child)
            elif name == 'img':
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                add_docx_image(p, child)
            elif name == 'hr':
                continue
            else:
                walk(child)

    def walk_list(list_tag, style, depth):
        for li in list_tag.find_all('li', recursive=False):
            p = doc.add_paragraph(style=style if depth == 1 else f'{style} {depth}')
            inner_list = None
            for child in li.children:
                cname = getattr(child, 'name', None)
                if cname in ('ul', 'ol'):
                    inner_list = child
                else:
                    add_inline_runs(p, child)
            if inner_list is not None:
                walk_list(inner_list, style, depth + 1)

    def walk_table(table_tag):
        rows = table_tag.find_all('tr')
        if not rows:
            return
        ncols = max(len(r.find_all(['td', 'th'])) for r in rows)
        table = doc.add_table(rows=len(rows), cols=ncols)
        table.style = 'Table Grid'
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        for ri, tr in enumerate(rows):
            cells = tr.find_all(['td', 'th'])
            for ci, td in enumerate(cells):
                cell = table.cell(ri, ci)
                cell.paragraphs[0].text = ''
                add_inline_runs(cell.paragraphs[0], td)
                if td.name == 'th':
                    for run in cell.paragraphs[0].runs:
                        run.bold = True

    def walk_pre(pre_tag):
        code_text = pre_tag.get_text()
        for line in code_text.splitlines() or ['']:
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            set_paragraph_shading(p, 'FAF7F8')
            run = p.add_run(line if line else '')
            run.font.name = DOCX_MONO_FONT
            run.font.size = Pt(9.5)
            rpr = run._element.get_or_add_rPr()
            rfonts = rpr.find(qn('w:rFonts'))
            if rfonts is None:
                rfonts = OxmlElement('w:rFonts')
                rpr.append(rfonts)
            rfonts.set(qn('w:eastAsia'), DOCX_MONO_FONT)
        doc.add_paragraph()

    def walk_blockquote(bq_tag):
        for child in bq_tag.children:
            cname = getattr(child, 'name', None)
            if cname == 'p':
                p = doc.add_paragraph()
                p.paragraph_format.left_indent = Cm(0.74)
                add_inline_runs(p, child)
            elif cname is None:
                text = str(child).strip()
                if text:
                    p = doc.add_paragraph()
                    p.paragraph_format.left_indent = Cm(0.74)
                    p.add_run(text)
            else:
                walk(child)

    body = soup.body if soup.body else soup
    walk(body)

    doc.save(output_docx)
    print(f'DOCX generated via python-docx: {output_docx}')


def _patch_pdfa4_output():
    """补齐 WeasyPrint 的 pdf/a-4u 输出与 ISO 19005-4 的差异。

    1. 6.7.3 规定非 4e/4f 的 PDF/A-4 不得带 pdfaid:conformance，而该变体固定写 "U"；
    2. 6.7.3 要求 XMP 带 pdfaid:rev="2020"，而 WeasyPrint 从不写 rev 属性；
    3. 6.2.2 禁止内容流出现 ISO 32000-2 未定义的操作符，而上游 SVG 渲染在部分
       图形（如 shields.io 徽章）上会写入 nan 坐标，产生非法操作符；
    4. 6.2.7.1 要求图像字典的 Interpolate 为 false，而上游按 image-rendering
       的默认值（auto）写 true，与 PDF/A 冲突。
    四处在渲染阶段修正，避免对已写出的 PDF 字节做改写。
    """
    import math
    import pydyf
    from weasyprint.pdf import metadata as wp_metadata
    from weasyprint.images import RasterImage

    cls = wp_metadata.DocumentMetadata
    if not (hasattr(cls, 'include_in_pdf')
            and hasattr(cls, 'generate_rdf_metadata')):
        # 上游重构了元数据接口时不做修补，由 CI 的 veraPDF 校验暴露问题
        return
    if not getattr(cls.include_in_pdf, '_mdconv_pdfa4', False):
        original_include = cls.include_in_pdf
        original_generate = cls.generate_rdf_metadata

        def include_in_pdf(self, pdf, variant, version, conformance, compress):
            if variant == 'a' and version >= 4:
                conformance = None
            return original_include(
                self, pdf, variant, version, conformance, compress)

        def generate_rdf_metadata(self, variant, version, conformance):
            data = original_generate(self, variant, version, conformance)
            if variant == 'a' and version >= 4:
                data = data.replace(b'pdfaid:part="4"',
                                    b'pdfaid:part="4" pdfaid:rev="2020"')
            return data

        include_in_pdf._mdconv_pdfa4 = True
        cls.include_in_pdf = include_in_pdf
        cls.generate_rdf_metadata = generate_rdf_metadata

    # NaN/Inf 坐标在 PDF 中会序列化为未定义的 nan/inf 操作符；
    # pydyf 所有图元都经 _to_bytes 格式化，在此统一折算为 0
    # （NaN 图形本就不显示，折算后宽度或高度为 0，视觉无变化）
    if not getattr(pydyf._to_bytes, '_mdconv_pdfa4', False):
        original_to_bytes = pydyf._to_bytes

        def _to_bytes(item):
            if isinstance(item, float) and not math.isfinite(item):
                item = 0.0
            return original_to_bytes(item)

        _to_bytes._mdconv_pdfa4 = True
        pydyf._to_bytes = _to_bytes

    # Interpolate 只影响阅读器缩放时的平滑方式，不改变图像像素数据；
    # PDF/A 要求为 false，故对位图统一关闭
    if not getattr(RasterImage.get_x_object, '_mdconv_pdfa4', False):
        original_get_x_object = RasterImage.get_x_object

        def get_x_object(self, interpolate, dpi_ratio):
            return original_get_x_object(self, False, dpi_ratio)

        get_x_object._mdconv_pdfa4 = True
        RasterImage.get_x_object = get_x_object


def build_toc_page(html_text: str, depth: int) -> str:
    """按正文标题生成目录页（替代把源目录文件整篇排版成页）。

    条目复用正文标题的锚点与文本，页码由 start.html 中的
    target-counter 在排版阶段计算，因此目录页码与页脚页码天然一致；
    深度与 PDF 书签相同，以 Markdown 标题级别计（1 为章标题）。
    """
    soup = BeautifulSoup(html_text, 'html.parser')
    entries = []
    for tag in soup.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']):
        # mdconv 把 Markdown 标题统一下移一级（# → h2），故减 1 还原级别
        level = int(tag.name[1]) - 1
        if level < 1 or level > depth:
            continue
        text = tag.get_text(' ', strip=True)
        hid = tag.get('id')
        if not text or not hid:
            continue
        entries.append((level, hid, text))
    if not entries:
        return ''

    lines = ['<div class="toc-page">',
             f'  <div class="toc-heading">{TOC_PAGE_TITLE}</div>']
    for level, hid, text in entries:
        lines.append(
            f'  <div class="toc-line toc-level-{level}">'
            f'<a href="#{hid}">{html_escape(text)}</a></div>')
    lines.append('</div>\n')
    return '\n'.join(lines)


def build_bookmark_css(depth: int) -> str:
    """生成 PDF 书签层级规则（Markdown 标题级别 → 书签层级）。

    mdconv 把 Markdown 标题统一下移一级（# → h2），故 Markdown 第 N 级
    对应 h{N+1}；超出深度的标题显式关闭书签，覆盖 start.html 的兜底规则。
    """
    rules = []
    for level in range(1, min(depth, 6) + 1):
        rules.append(f'h{level + 1} {{ bookmark-level: {level}; }}')
    for level in range(depth + 1, 6):
        rules.append(f'h{level + 1} {{ bookmark-level: none; }}')
    return '\n'.join(rules)


def absolutize_pdf_assets(html_text: str) -> str:
    """把 PDF 版 HTML 中指向仓库资源的相对 URL 换成 file:// 绝对 URL。

    start.html 用 ../fonts/ 与 ../highlight.css 引用内置字体与高亮样式，
    这对位于仓库根下的 build 目录成立；但输出目录可能在别处（测试用临时
    目录、-o 指定外部路径），相对路径会让 WeasyPrint 找不到字体而回退系统
    字体，中文缺字形时正文会变成不可提取的 CID 编码。
    """
    base = Path(os.path.dirname(os.path.abspath(START_HTML))).as_uri()
    html_text = html_text.replace('url("../fonts/', f'url("{base}/fonts/')
    html_text = html_text.replace(
        'href="../highlight.css"', f'href="{base}/highlight.css"')
    return html_text


def main(docdir: str, build_dir: str = BUILD_DIR, max_workers=None,
         title=None, author=None, language='zh-CN',
         make_pdf=True, make_epub=True, make_docx=True, formulas_enabled=True,
         bookmark_depth=DEFAULT_BOOKMARK_DEPTH, make_pdf_ua=False,
         formula_engine='auto', remote_images=True):
    # 公式缓存目录在每次 main() 时从不可变默认值独立解析，避免上一次调用
    # 通过 MDCONV_FORMULA_CACHE 设置的临时值泄漏到下一次构建
    global FORMULA_CACHE_DIR
    FORMULA_CACHE_DIR = (
        os.environ.get('MDCONV_FORMULA_CACHE') or _DEFAULT_FORMULA_CACHE_DIR)
    # 后端策略同样经环境变量传给 worker（Windows spawn 会继承当前环境）
    os.environ['MDCONV_FORMULA_ENGINE'] = formula_engine

    # 输出目录会被 rmtree，先排除会删除源文档/用户目录的危险取值
    _check_output_dir(build_dir, docdir)
    prepare_build_dir(build_dir)

    # 检测公式后端（LaTeX 优先，可选 MathJax + Bun）
    engine = find_latex_engine()
    mathjax = find_mathjax_renderer()
    if formulas_enabled:
        if formula_engine == 'latex':
            if engine:
                print(f"公式渲染支持: 已启用 (引擎: {engine})")
            else:
                print("公式渲染支持: 未启用 (指定了 LaTeX，但未找到引擎)")
        elif formula_engine == 'mathjax':
            if mathjax:
                print("公式渲染支持: 已启用 (后端: MathJax + Bun；中文公式保留原文)")
            else:
                print("公式渲染支持: 未启用 (指定了 MathJax，但未找到 bun 或 tools/mathjax/node_modules)")
        elif engine:
            print(f"公式渲染支持: 已启用 (引擎: {engine})")
        elif mathjax:
            print("公式渲染支持: 已启用 (未找到 LaTeX，退回 MathJax + Bun；中文公式保留原文)")
        else:
            print("公式渲染支持: 未启用 (未找到 LaTeX 或 MathJax 后端，如需公式支持请安装 MiKTeX/TeX Live，"
                  "或安装 bun 后在 tools/mathjax 执行 bun install)")
    else:
        print("公式渲染支持: 已禁用 (--no-formula)")

    # 若 docdir 下存在 book-logo.png，则复制到 build/images 并在后续生成中作为封面使用
    logo_src = resolve_within(docdir, 'book-logo.png')
    # codeql[py/path-injection] 文档目录来自 CLI 参数
    if logo_src and os.path.exists(logo_src):
        try:
            # codeql[py/path-injection] 文档目录来自 CLI 参数
            shutil.copy(logo_src, os.path.join(IMAGES_DIR, 'book-logo.png'))
            print('Found book-logo.png -> copied to build/images and will be used as cover')
        except Exception as e:
            print(f'Failed to copy book-logo.png: {_safe_log_text(e)}')

    # 处理 SUMMARY.md（同样限制在文档目录内，防符号链接指向目录外）
    summ = resolve_within(docdir, SUMMARY_FILE)
    if summ is None:
        raise SystemExit(f'文档目录缺少 {SUMMARY_FILE}: {docdir}')
    # codeql[py/path-injection] 文档目录来自 CLI 参数
    with open(summ, 'r', encoding='utf-8') as f:
        content = f.read()
    summary_md = re.sub(r'## (.+)$', r'[\1](rawchaptertext:\1)', content, flags=re.MULTILINE)
    summary_build = os.path.join(build_dir, 'summary.md')
    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    with _open_write(summary_build, 'w', encoding='utf-8') as f:
        f.write(summary_md)

    # 提取文件列表
    # [^\]] / [^)] 消除 .*? 的歧义切分（CodeQL polynomial-redos），行为等价
    files = re.findall(r'\[[^\]]*\]\(([^)]*)\)', summary_md)

    # 目录由各格式的原生导航承担（PDF 侧边栏书签 / EPUB nav / Word 目录域），
    # 源目录文件（默认 mu-lu.md）不再单独排版成页，并从正文条目中剔除，
    # 避免把整份目录当普通章节再渲染一遍；
    # PDF 另在正文前生成一页由标题构建的目录（见 build_toc_page），供打印翻阅
    toc_rel_path = DEFAULT_TOC_FILE if os.path.exists(
        # codeql[py/path-injection] 文档目录来自 CLI 参数
        os.path.join(docdir, DEFAULT_TOC_FILE)) else None
    if toc_rel_path in files:
        files = [f for f in files if f != toc_rel_path]

    # 生成合并 HTML（使用多进程）
    # 在启动 worker 之前清理上次被强杀进程遗留的缓存临时文件：
    # 只在主进程、且没有任何 worker 正在写入时扫描，避免删除活动写入
    _cleanup_stale_cache_temps(FORMULA_CACHE_DIR)
    combined_html = os.path.join(build_dir, FINAL_HTML)
    combine_markdown_to_html_parallel(docdir, files, combined_html,
                                      max_workers=max_workers,
                                      formulas_enabled=formulas_enabled,
                                      remote_images=remote_images)

    # 合并 start.html + combined.html
    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    
    with open(combined_html, 'r', encoding='utf-8') as f2:
        combined_content = f2.read()
    with open(START_HTML, 'r', encoding='utf-8') as f1:
        start_html_content = f1.read()

    # 如果存在封面图片（已被复制到 build/images/book-logo.png），将其插入为第一页面
    cover_html = ''
    possible_cover = os.path.join(IMAGES_DIR, 'book-logo.png')
    # codeql[py/path-injection] images 目录由 CLI 输出目录派生
    if os.path.exists(possible_cover):
        # 插入一个简单的封面 HTML，尽量保证单独占一页（含主色渐变装饰条，
        # 色值与 start.html 的 FreeBSD-Ask VitePress 主题令牌保持一致）
        # 封面不设 page-break-after：章标题自带「前分页」，两边都设会叠出空白页
        cover_html = ('<div class="cover-page" style="display:flex; '
                      'flex-direction:column; align-items:center; justify-content:center; height:100vh;">'
                      '<img src="images/book-logo.png" alt="Cover" style="max-width:85%; max-height:65vh; display:block; margin:auto;"/>'
                      '<div style="width:7cm; height:3px; margin-top:1.4cm; border-radius:2px; '
                      'background:linear-gradient(90deg, #FF0072 0%, #F3714B 55%, #F8C27B 100%);"></div>'
                      '</div>\n')

    # 将封面与正文插入 start.html 的 <body> 内部，
    # 保证 HTML 结构规范（依赖解析容错会丢失 body 外内容，如 Word 导出）
    body_close = start_html_content.find('</body>')

    def _merge(body_html):
        if body_close != -1:
            return (start_html_content[:body_close] + body_html
                    + start_html_content[body_close:])
        return body_html + start_html_content

    merged = _merge(cover_html + '\n' + combined_content + '\n')
    final_html = os.path.join(build_dir, FINAL_HTML)
    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    with _open_write(final_html, 'w', encoding='utf-8') as f:
        f.write(merged)
    print(f'Merged HTML saved to {final_html}')

    # PDF 专用版本：在封面之后插入目录页，并按 bookmark_depth 注入书签层级；
    # EPUB 的 nav 与 Word 的 TOC 域各有实现，故仍读不含目录页的 final.html
    toc_html = build_toc_page(combined_content, bookmark_depth)
    pdf_merged = _merge(cover_html + '\n' + toc_html
                        + combined_content + '\n')
    bookmark_style = f'<style>\n{build_bookmark_css(bookmark_depth)}\n</style>\n'
    head_close = pdf_merged.find('</head>')
    if head_close != -1:
        pdf_merged = (pdf_merged[:head_close] + bookmark_style
                      + pdf_merged[head_close:])
    pdf_html = os.path.join(build_dir, PDF_HTML)
    # codeql[py/path-injection] 路径由 CLI 输出目录派生
    with _open_write(pdf_html, 'w', encoding='utf-8') as f:
        f.write(absolutize_pdf_assets(pdf_merged))

    # 默认元数据从 start.html 读取
    if title is None or author is None:
        with open(START_HTML, 'r', encoding='utf-8') as f:
            meta_soup = BeautifulSoup(f, 'html.parser')
        if title is None:
            t = meta_soup.find('title')
            title = t.get_text().strip() if t else 'My Book'
        if author is None:
            m = meta_soup.find('meta', attrs={'name': 'author'})
            author = m.get('content', '').strip() if m else None

    # 生成 PDF（WeasyPrint 在此处才导入，见文件头说明）
    if make_pdf:
        from weasyprint import HTML
        from weasyprint.text.fonts import FontConfiguration

        _patch_pdfa4_output()
        font_conf = FontConfiguration()
        # 渲染期只允许 start.html 实际引用的仓库资源与构建目录，
        # 不把整个工作目录当作 allowed root（避免 file: 读取任意工作区文件）
        start_root = os.path.dirname(os.path.abspath(START_HTML))
        pdf_asset_roots = (
            os.path.join(start_root, 'fonts'),
            os.path.join(start_root, 'highlight.css'),
            build_dir,
        )
        # PDF/A-4U（ISO 19005-4:2020，基于 PDF 2.0 / ISO 32000-2，U 级）；
        # 变体本身会设 2.0，但显式传值优先于变体默认值，两者须保持一致
        print('Generating PDF/A-4 (this may take a while)...')
        HTML(pdf_html,
             url_fetcher=build_pdf_url_fetcher(
                 pdf_asset_roots, allow_remote=remote_images)).write_pdf(
            os.path.join(build_dir, FINAL_PDF),
            font_config=font_conf,
            pdf_version='2.0',
            pdf_variant='pdf/a-4u',
            metadata=True,
        )
        print(f'PDF generated: {os.path.join(build_dir, FINAL_PDF)}')

        # 无障碍版本：tagged PDF/UA-1（ISO 14289-1:2014，基于 PDF 1.7），
        # 带结构树供读屏器使用；HTML 的 lang 属性会成为文档 /Lang。
        # A 变体不含 tag 结构；UA-1 按 1.x 文件头渲染，与 PDF/A-4（2.0）
        # 分别生成，veraPDF 的 ua1 profile 也按 1.x 头校验
        if make_pdf_ua:
            print('Generating PDF/UA-1 (tagged, this may take a while)...')
            HTML(pdf_html,
                 url_fetcher=build_pdf_url_fetcher(
                     pdf_asset_roots, allow_remote=remote_images)).write_pdf(
                os.path.join(build_dir, FINAL_PDF_UA),
                font_config=font_conf,
                pdf_version='1.7',
                pdf_variant='pdf/ua-1',
                metadata=True,
            )
            print(f'PDF/UA generated: {os.path.join(build_dir, FINAL_PDF_UA)}')
    else:
        print('已跳过 PDF 生成 (--no-pdf)')

    # 生成 EPUB（包含 start.html 的样式、CSS 与字体）
    if make_epub:
        epub_path = os.path.join(build_dir, FINAL_EPUB)
        generate_epub_with_ebooklib(final_html, START_HTML, epub_path,
                                    title=title, author=author, language=language)
    else:
        print('已跳过 EPUB 生成 (--no-epub)')

    # 生成 Word 文档
    if make_docx:
        docx_path = os.path.join(build_dir, FINAL_DOCX)
        generate_docx_with_pydocx(final_html, docx_path,
                                  title=title, author=author, language=language)
    else:
        print('已跳过 Word 生成 (--no-docx)')


if __name__ == '__main__':
    # 确保在 Windows 上多进程能正常工作
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description='从 Markdown 生成 PDF 和 EPUB')
    parser.add_argument('docdir', type=str, help='文档根目录')
    parser.add_argument('-o', '--output', type=str, default=BUILD_DIR,
                        help='输出目录（默认 build）')
    parser.add_argument('--no-pdf', action='store_true',
                        help='跳过 PDF 生成')
    parser.add_argument('--no-epub', action='store_true',
                        help='跳过 EPUB 生成')
    parser.add_argument('--no-docx', action='store_true',
                        help='跳过 Word 文档生成')
    parser.add_argument('--no-formula', action='store_true',
                        help='跳过 LaTeX 公式渲染')
    parser.add_argument('--no-remote-images', action='store_true',
                        help='不下载文档中的远程图片，统一换成占位图'
                             '（处理不可信文档时建议开启）')
    parser.add_argument('--formula-engine', type=str, default='auto',
                        choices=['auto', 'latex', 'mathjax'],
                        help='公式渲染后端：auto（默认，LaTeX 优先，无 LaTeX 时退回 '
                             'MathJax）、latex、mathjax')
    parser.add_argument('-j', '--workers', type=int, default=None,
                        help='并行进程数（默认 CPU 核数，上限 16）')
    parser.add_argument('--title', type=str, default=None,
                        help='书籍标题（默认读取 start.html 的 <title>）')
    parser.add_argument('--author', type=str, default=None,
                        help='作者（默认读取 start.html 的 meta author）')
    parser.add_argument('--language', type=str, default='zh-CN',
                        help='书籍语言（默认 zh-CN）')
    parser.add_argument('--bookmark-depth', type=int, default=DEFAULT_BOOKMARK_DEPTH,
                        choices=range(1, 7), metavar='{1-6}',
                        help='PDF 书签与目录的标题深度，按 Markdown 标题级别计'
                             '（默认 2，即到二级标题 ##）')
    parser.add_argument('--pdf-ua', action='store_true',
                        help='额外生成无障碍版 PDF（tagged PDF/UA-1，默认不生成）')
    args = parser.parse_args()
    main(args.docdir, build_dir=args.output, max_workers=args.workers,
         title=args.title, author=args.author, language=args.language,
         make_pdf=not args.no_pdf, make_epub=not args.no_epub,
         make_docx=not args.no_docx, formulas_enabled=not args.no_formula,
         bookmark_depth=args.bookmark_depth,
         make_pdf_ua=args.pdf_ua,
         formula_engine=args.formula_engine,
         remote_images=not args.no_remote_images)
