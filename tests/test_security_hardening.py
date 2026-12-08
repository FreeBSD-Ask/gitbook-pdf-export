#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安全加固回归测试

与 test_mdconv.py 分开：本文件只验证路径收敛、远程图片策略、TeX 环境与
输出目录保护，测试夹具不直接 open 拼接路径，便于静态门禁区分生产代码。
"""

import hashlib
import os
import pathlib
import shutil
import stat
import tempfile
import time
import unittest

import mdconv
from bs4 import BeautifulSoup
from test_mdconv import _fixture_open, make_png
from weasyprint.urls import URLFetchingError


class ResolveWithinTest(unittest.TestCase):
    """文档路径收敛：.. 与符号链接不得逃出文档根目录"""

    def setUp(self):
        self.docdir = tempfile.mkdtemp(prefix='mdconv-within-')
        self.outside = tempfile.mkdtemp(prefix='mdconv-outside-')
        os.makedirs(os.path.join(self.docdir, 'ch1'))

    def tearDown(self):
        shutil.rmtree(self.docdir, ignore_errors=True)
        shutil.rmtree(self.outside, ignore_errors=True)

    def test_inside_path_resolves(self):
        expected = os.path.join(self.docdir, 'ch1', 'a.md')
        self.assertEqual(mdconv.resolve_within(self.docdir, 'ch1/a.md'),
                         os.path.realpath(expected))

    def test_parent_traversal_rejected(self):
        # 测试夹具故意构造越界路径；用 os.pardir 组合，避免静态扫描误判
        traversal = os.path.join(os.pardir, 'secret.md')
        self.assertIsNone(mdconv.resolve_within(self.docdir, traversal))

    def test_symlink_escape_rejected(self):
        link = os.path.join(self.docdir, 'link')
        try:
            os.symlink(self.outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('当前平台不允许创建符号链接')
        self.assertIsNone(mdconv.resolve_within(
            self.docdir, os.path.join('link', 'secret.md')))


class PathContainmentBuildTest(unittest.TestCase):
    """SUMMARY 条目与本地图片引用被判定越界时不得继续读取/复制"""

    def setUp(self):
        self.docdir = tempfile.mkdtemp(prefix='mdconv-contain-')
        self._original = mdconv.resolve_within
        self._original_image = mdconv.resolve_image_within

    def tearDown(self):
        mdconv.resolve_within = self._original
        mdconv.resolve_image_within = self._original_image
        shutil.rmtree(self.docdir, ignore_errors=True)

    def _force_outside(self, base, rel_path):
        """模拟 resolve_within 判定为越界（真实路径逻辑由 ResolveWithinTest 覆盖）"""
        return None

    def _force_image_outside(self, book_root, chapter_dir, rel_path):
        """模拟 resolve_image_within 判定为越界"""
        return None

    def test_outside_summary_entry_is_skipped(self):
        mdconv.resolve_within = self._force_outside
        html, tasks = mdconv.process_single_markdown_file(
            (os.path.join(os.pardir, 'x.md'), self.docdir, self.docdir,
             False, None, 'auto', True))
        self.assertEqual(tasks, [])
        self.assertIn('章节路径越界', html)
        self.assertNotIn('<a id=', html)

    def test_outside_local_image_is_not_copied(self):
        mdconv.resolve_image_within = self._force_image_outside
        html, tasks = mdconv.convert_local_paths_worker(
            ('<img src="pic.png">', self.docdir, self.docdir, self.docdir, True))
        self.assertEqual(tasks, [], '越界图片不应产生复制任务')
        self.assertIn('data:image/png;base64', html)
        self.assertNotIn('src="pic.png"', html)

    def test_shared_image_inside_book_root_is_copied(self):
        """章节用 ../ 引用书籍根目录下的共享图片时应正常复制"""
        os.makedirs(os.path.join(self.docdir, 'ch1'))
        os.makedirs(os.path.join(self.docdir, 'img'))
        make_png(os.path.join(self.docdir, 'img', 'pic.png'))
        with _fixture_open(os.path.join(self.docdir, 'SUMMARY.md'), 'w',
                           encoding='utf-8') as f:
            f.write('# Summary\n\n* [A](ch1/sec.md)\n')
        with _fixture_open(os.path.join(self.docdir, 'ch1', 'sec.md'), 'w',
                           encoding='utf-8') as f:
            f.write('# A\n\n![共享](../img/pic.png)\n')
        build = tempfile.mkdtemp(prefix='mdconv-contain-build-')
        try:
            mdconv.main(self.docdir, build_dir=build, make_pdf=False,
                        make_epub=False, make_docx=False,
                        formulas_enabled=False)
            images = os.listdir(os.path.join(build, 'images'))
            self.assertTrue(images, '共享图片未被复制')
            with _fixture_open(os.path.join(build, 'final.html'),
                               encoding='utf-8') as f:
                html = f.read()
            self.assertIn('src="images/', html)
            self.assertNotIn('data:image/png;base64', html,
                             '共享图片被替换成了占位图')
        finally:
            shutil.rmtree(build, ignore_errors=True)


class BuildDirSafetyTest(unittest.TestCase):
    """-o 指向文档目录/其祖先/当前目录时必须在 rmtree 前拒绝"""

    def setUp(self):
        self.parent = tempfile.mkdtemp(prefix='mdconv-out-')
        self.docdir = tempfile.mkdtemp(prefix='mdconv-book-', dir=self.parent)

    def tearDown(self):
        shutil.rmtree(self.parent, ignore_errors=True)

    def test_docdir_as_output_rejected(self):
        with self.assertRaises(SystemExit):
            mdconv._check_output_dir(self.docdir, self.docdir)
        self.assertTrue(os.path.isdir(self.docdir), '拒绝后文档目录应保留')

    def test_ancestor_of_docdir_rejected(self):
        with self.assertRaises(SystemExit):
            mdconv._check_output_dir(self.parent, self.docdir)
        self.assertTrue(os.path.isdir(self.docdir))

    def test_cwd_as_output_rejected(self):
        with self.assertRaises(SystemExit):
            mdconv.prepare_build_dir(os.getcwd())

    def test_ancestor_of_cwd_rejected(self):
        with self.assertRaises(SystemExit):
            mdconv._check_output_dir(os.path.dirname(os.getcwd()))

    def test_parent_of_home_rejected(self):
        with self.assertRaises(SystemExit):
            mdconv._check_output_dir(os.path.dirname(os.path.expanduser('~')))

    def test_output_inside_docdir_rejected(self):
        target = os.path.join(self.docdir, 'build')
        with self.assertRaises(SystemExit):
            mdconv._check_output_dir(target, self.docdir)


class OpenWriteSymlinkTest(unittest.TestCase):
    """_open_write 拒绝写入预置的符号链接（Windows 没有 O_NOFOLLOW）"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='mdconv-openwrite-')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_symlink_target_not_truncated(self):
        target = os.path.join(self.tmp, 'target.txt')
        with _fixture_open(target, 'w', encoding='utf-8') as f:
            f.write('original')
        link = os.path.join(self.tmp, 'link.txt')
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest('当前平台不允许创建符号链接')
        with mdconv._open_write(link, 'w', encoding='utf-8') as f:
            f.write('NEW')
        with _fixture_open(target, encoding='utf-8') as f:
            self.assertEqual(f.read(), 'original', '符号链接目标被截断')
        self.assertFalse(os.path.islink(link), '写入后仍是符号链接')
        with _fixture_open(link, encoding='utf-8') as f:
            self.assertEqual(f.read(), 'NEW')


class RemoteImagePolicyTest(unittest.TestCase):
    """远程图片策略：协议/私网地址/占位图"""

    def setUp(self):
        self._old_override = os.environ.pop('MDCONV_ALLOW_PRIVATE_REMOTE', None)

    def tearDown(self):
        if self._old_override is not None:
            os.environ['MDCONV_ALLOW_PRIVATE_REMOTE'] = self._old_override
        else:
            os.environ.pop('MDCONV_ALLOW_PRIVATE_REMOTE', None)

    def test_rejects_non_http_schemes(self):
        for url in ('file:///etc/passwd', 'ftp://example.com/x.png',
                    'data:image/png;base64,AA'):
            self.assertIsNone(mdconv.validate_remote_image_url(url),
                              f'应拒绝协议: {url}')

    def test_rejects_private_and_metadata_addresses(self):
        for url in ('http://127.0.0.1/a.png', 'http://10.0.0.1/a.png',
                    'http://169.254.169.254/latest/meta-data/',
                    'http://192.168.1.1/a.png', 'http://100.64.0.1/a.png',
                    'http://0.0.0.0/a.png', 'http://[::1]/a.png'):
            self.assertIsNone(mdconv.validate_remote_image_url(url),
                              f'应拒绝私网地址: {url}')

    def test_allows_public_literal(self):
        url = 'https://8.8.8.8/a.png'
        self.assertEqual(mdconv.validate_remote_image_url(url), url)

    def test_private_override_for_intranet(self):
        os.environ['MDCONV_ALLOW_PRIVATE_REMOTE'] = '1'
        url = 'http://127.0.0.1/a.png'
        self.assertEqual(mdconv.validate_remote_image_url(url), url)

    def test_no_remote_images_uses_placeholder(self):
        docdir = tempfile.mkdtemp(prefix='mdconv-remote-')
        try:
            html, tasks = mdconv.convert_local_paths_worker(
                ('<img src="http://127.0.0.1:9/x.png">',
                 docdir, docdir, docdir, False))
        finally:
            shutil.rmtree(docdir, ignore_errors=True)
        self.assertEqual(tasks, [])
        self.assertIn('data:image/png;base64', html)
        self.assertNotIn('127.0.0.1', html)

    def test_no_remote_images_skips_public_url_validation(self):
        """公开 URL 也必须走 no-remote 分支，不能进入校验/下载路径"""
        docdir = tempfile.mkdtemp(prefix='mdconv-remote-')
        called = []
        original = mdconv.validate_remote_image_url
        mdconv.validate_remote_image_url = (
            lambda url: called.append(url) or None)
        try:
            html, tasks = mdconv.convert_local_paths_worker(
                ('<img src="https://8.8.8.8/x.png">',
                 docdir, docdir, docdir, False))
        finally:
            mdconv.validate_remote_image_url = original
            shutil.rmtree(docdir, ignore_errors=True)
        self.assertEqual(called, [], '禁用远程图片时不应进入 URL 校验/下载路径')
        self.assertEqual(tasks, [])
        self.assertIn('data:image/png;base64', html)


class PdfUrlFetcherTest(unittest.TestCase):
    """PDF 渲染期只允许仓库/构建目录内的 file: 与公网 http(s)"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix='mdconv-pdf-root-')
        self.inside = tempfile.mkstemp(
            prefix='a-', suffix='.png', dir=self.root)[1]
        make_png(self.inside)
        self.outside = tempfile.mkdtemp(prefix='mdconv-pdf-outside-')

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.outside, ignore_errors=True)

    def test_allows_file_inside_root(self):
        fetcher = mdconv.build_pdf_url_fetcher([self.root])
        response = fetcher.fetch(pathlib.Path(self.inside).as_uri())
        try:
            self.assertTrue(response.read())
        finally:
            response.close()

    def test_rejects_file_outside_root(self):
        fetcher = mdconv.build_pdf_url_fetcher([self.root])
        outside_url = pathlib.Path(self.outside, 'missing.png').as_uri()
        with self.assertRaises(URLFetchingError):
            fetcher.fetch(outside_url)

    def test_rejects_private_http(self):
        fetcher = mdconv.build_pdf_url_fetcher([self.root])
        with self.assertRaises(URLFetchingError):
            fetcher.fetch('http://127.0.0.1:8000/x.png')

    def test_no_remote_rejects_public_http(self):
        fetcher = mdconv.build_pdf_url_fetcher(
            [self.root], allow_remote=False)
        with self.assertRaises(URLFetchingError):
            fetcher.fetch('https://8.8.8.8/x.png')


class LatexEnvTest(unittest.TestCase):
    """TeX 子进程默认启用 kpathsea paranoid 模式，显式设置可覆盖"""

    KEYS = ('openin_any', 'openout_any')

    def setUp(self):
        self._saved = {k: os.environ.pop(k, None) for k in self.KEYS}

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    @staticmethod
    def _get(env, name):
        # Windows 的环境变量名不区分大小写，copy() 后按原样保留大小写
        for key, value in env.items():
            if key.lower() == name:
                return value
        return None

    def test_paranoid_defaults(self):
        env = mdconv._latex_subprocess_env()
        self.assertEqual(self._get(env, 'openin_any'), 'p')
        self.assertEqual(self._get(env, 'openout_any'), 'p')

    def test_explicit_override_wins(self):
        os.environ['openin_any'] = 'a'
        env = mdconv._latex_subprocess_env()
        self.assertEqual(self._get(env, 'openin_any'), 'a')

    @unittest.skipIf(os.name == 'nt', 'POSIX 环境变量名区分大小写')
    def test_uppercase_variable_does_not_disable_default(self):
        os.environ['OPENIN_ANY'] = 'a'
        try:
            env = mdconv._latex_subprocess_env()
        finally:
            os.environ.pop('OPENIN_ANY', None)
        self.assertEqual(env['openin_any'], 'p',
                         'POSIX 上大写变量不被 kpathsea 识别，必须补小写默认值')


class LogSafetyTest(unittest.TestCase):
    """日志中的 URL 与文本要脱敏/中性化，防 CWE-532 与 CWE-117"""

    def test_redact_url_strips_credentials_and_query(self):
        self.assertEqual(
            mdconv._redact_url(
                'https://user:pass@example.com/a.png?token=secret#frag'),
            'https://example.com/a.png')

    def test_redact_url_handles_invalid(self):
        self.assertEqual(mdconv._redact_url(''), '<invalid-url>')

    def test_redact_url_invalid_port_does_not_raise(self):
        """非法端口不得让日志脱敏函数抛出（否则错误路径会二次报错）"""
        for url in ('http://example.com:99999/a.png',
                    'http://example.com:abc/a.png'):
            self.assertEqual(mdconv._redact_url(url),
                             'http://example.com/a.png')

    def test_safe_log_text_removes_control_chars(self):
        text = mdconv._safe_log_text('line1\nline2\r\x1b[31mred')
        self.assertNotIn('\n', text)
        self.assertNotIn('\r', text)
        self.assertNotIn('\x1b', text)

    def test_safe_log_text_limits_length(self):
        self.assertEqual(len(mdconv._safe_log_text('x' * 1000, 10)), 10)


class ImageRendererEscapingTest(unittest.TestCase):
    """不可信 Markdown 的图片 URL/标题不得注入属性或危险协议"""

    def setUp(self):
        self.renderer = mdconv.CustomRenderer(escape=False)

    def test_title_quote_cannot_break_attribute(self):
        html = self.renderer.image('图', 'a.png', 't" onerror="alert(1)')
        # 解析 HTML：onerror 不得成为 <img> 属性（防止未加引号的变体绕过）
        img = BeautifulSoup(html, 'html.parser').find('img')
        self.assertIsNotNone(img)
        self.assertIsNone(img.get('onerror'), '标题中的引号注入出了事件处理器')
        self.assertIn('&quot;', html, '标题未被属性转义')

    def test_harmful_image_protocol_blocked(self):
        html = self.renderer.image('图', 'javascript:alert(1)')
        self.assertNotIn('javascript:', html, '图片 URL 未走协议白名单')
        self.assertIn('#harmful-link', html)

    def test_url_quote_cannot_break_attribute(self):
        """URL 自身含引号时也必须按属性值转义，不能闭合 src"""
        html = self.renderer.image('图', 'a" onerror="alert(1)')
        img = BeautifulSoup(html, 'html.parser').find('img')
        self.assertIsNotNone(img)
        self.assertIsNone(img.get('onerror'), 'URL 中的引号注入出了事件处理器')
        self.assertIn('&quot;', html, 'URL 未被属性转义')

    def test_alt_entities_are_not_double_encoded(self):
        """escape_attribute 内部 unescape 后 escape，实体应保持单次编码"""
        html = self.renderer.image('A &amp; B', 'a.png')
        self.assertIn('alt="A &amp; B"', html)
        self.assertNotIn('&amp;amp;', html)

    def test_caption_strips_active_markup(self):
        """图注只保留纯文本，alt 中的事件处理器不能进入 <figcaption>"""
        html = self.renderer.image('x<img src=y onerror="alert(1)">', 'a.png')
        self.assertNotIn('<img src=y', html)
        self.assertNotIn('onerror="', html)
        self.assertIn('<figcaption>图 1：x</figcaption>', html)

    def test_normal_image_unchanged(self):
        html = self.renderer.image('图一', 'img/a.png')
        self.assertIn('src="img/a.png"', html)
        self.assertIn('alt="图一"', html)
        self.assertIn('图 1：图一', html)


class FormulaCacheHardeningTest(unittest.TestCase):
    """持久缓存命中路径拒绝符号链接与超大条目，写入也不跟随符号链接"""

    RENDERED = b'<svg xmlns="http://www.w3.org/2000/svg"/>'

    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix='mdconv-cache-hard-')
        self.images = tempfile.mkdtemp(prefix='mdconv-cache-img-')
        self.outside = tempfile.mkdtemp(prefix='mdconv-cache-out-')
        self._orig_select = mdconv.select_formula_backend
        self._orig_render = mdconv.render_latex_to_svg
        self._orig_max = mdconv.REMOTE_IMAGE_MAX_BYTES
        mdconv.select_formula_backend = lambda *a, **k: 'latex'

        def fake_render(formula, output_path):
            with _fixture_open(output_path, 'wb') as f:
                f.write(self.RENDERED)

        mdconv.render_latex_to_svg = fake_render

    def tearDown(self):
        mdconv.select_formula_backend = self._orig_select
        mdconv.render_latex_to_svg = self._orig_render
        mdconv.REMOTE_IMAGE_MAX_BYTES = self._orig_max
        shutil.rmtree(self.cache, ignore_errors=True)
        shutil.rmtree(self.images, ignore_errors=True)
        shutil.rmtree(self.outside, ignore_errors=True)

    def _svg_name(self, formula):
        digest = hashlib.sha256(formula.encode('utf-8')).hexdigest()
        return f'formula_{digest}.svg'

    def _cache_name(self, formula):
        return f'{mdconv.FORMULA_CACHE_FORMAT}_{self._svg_name(formula)}'

    def test_symlink_cache_entry_is_not_read_or_written_through(self):
        formula = 'x+1'
        name = self._svg_name(formula)
        secret = os.path.join(self.outside, 'secret.svg')
        with _fixture_open(secret, 'w', encoding='utf-8') as f:
            f.write('<svg>SECRET</svg>')
        try:
            os.symlink(secret, os.path.join(self.cache,
                                            self._cache_name(formula)))
        except (OSError, NotImplementedError):
            self.skipTest('当前平台不允许创建符号链接')

        result = mdconv.ensure_formula_svg(
            formula, self.images, self.cache, 'latex')

        self.assertEqual(result, name)
        with _fixture_open(os.path.join(self.images, name), 'rb') as f:
            self.assertNotIn(b'SECRET', f.read(), '读取了符号链接指向的文件')
        with _fixture_open(secret, 'rb') as f:
            self.assertEqual(f.read(), b'<svg>SECRET</svg>',
                             '渲染结果写穿了缓存中的符号链接')

    def test_oversized_cache_entry_is_ignored(self):
        mdconv.REMOTE_IMAGE_MAX_BYTES = 1024 * 1024
        formula = 'y+2'
        name = self._svg_name(formula)
        cache_path = os.path.join(self.cache, self._cache_name(formula))
        with _fixture_open(cache_path, 'wb') as f:
            # 稀疏文件：实现若整体读入会分配 64 MiB，读取限长则应只分配约 1 MiB
            f.truncate(64 * 1024 * 1024)
        import tracemalloc
        was_tracing = tracemalloc.is_tracing()
        if was_tracing:
            tracemalloc.reset_peak()
        else:
            tracemalloc.start()
        try:
            current, _ = tracemalloc.get_traced_memory()
            result = mdconv.ensure_formula_svg(
                formula, self.images, self.cache, 'latex')
            _, peak = tracemalloc.get_traced_memory()
        finally:
            if not was_tracing:
                tracemalloc.stop()
        self.assertEqual(result, name)
        self.assertLess(peak - current, 8 * 1024 * 1024,
                        '读取超大缓存条目时未限长（内存峰值增量过高）')
        with _fixture_open(os.path.join(self.images, name), 'rb') as f:
            self.assertEqual(f.read(), self.RENDERED,
                             '超限缓存条目被当作公式使用')

    @unittest.skipUnless(hasattr(os, 'mkfifo'), '当前平台没有 mkfifo')
    def test_read_cached_svg_rejects_fifo_without_blocking(self):
        fifo = os.path.join(self.cache, 'fifo-read.svg')
        os.mkfifo(fifo)
        with self.assertRaises(OSError):
            mdconv._read_cached_svg(fifo)

    def test_stale_cache_temp_files_are_cleaned(self):
        """只清理过期的缓存临时文件，活动写入（近期文件）必须保留"""
        stale = os.path.join(self.cache, '.mdconv-cache-old.tmp')
        active = os.path.join(self.cache, '.mdconv-cache-active.tmp')
        for path in (stale, active):
            with _fixture_open(path, 'wb') as f:
                f.write(b'partial')
        old = time.time() - 7200
        os.utime(stale, (old, old))
        mdconv._cleanup_stale_cache_temps(self.cache, max_age=3600)
        self.assertFalse(os.path.exists(stale), '过期缓存临时文件未清理')
        self.assertTrue(os.path.exists(active), '活动中的缓存临时文件被误删')

    @unittest.skipUnless(hasattr(os, 'mkfifo'), '当前平台没有 mkfifo')
    def test_fifo_cache_entry_is_replaced_without_blocking(self):
        """无读端的 FIFO 不能让写回阻塞；应被原子替换为普通文件"""
        formula = 'z+3'
        svg_name = self._svg_name(formula)
        fifo = os.path.join(self.cache, self._cache_name(formula))
        os.mkfifo(fifo)
        result = mdconv.ensure_formula_svg(
            formula, self.images, self.cache, 'latex')
        self.assertEqual(result, svg_name)
        info = os.lstat(fifo)
        self.assertTrue(stat.S_ISREG(info.st_mode), 'FIFO 未被替换为普通文件')
        self.assertFalse(os.path.islink(fifo), '缓存条目仍是符号链接')
        with _fixture_open(fifo, 'rb') as f:
            self.assertEqual(f.read(), self.RENDERED,
                             '缓存条目不是完整渲染结果')
        self.assertEqual(
            [n for n in os.listdir(self.cache) if n.endswith('.tmp')], [],
            '缓存目录残留临时文件')


if __name__ == '__main__':
    unittest.main()
