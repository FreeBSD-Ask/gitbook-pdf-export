#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安全加固回归测试

与 test_mdconv.py 分开：本文件只验证路径收敛、远程图片策略、TeX 环境与
输出目录保护，测试夹具不直接 open 拼接路径，便于静态门禁区分生产代码。
"""

import os
import pathlib
import shutil
import tempfile
import unittest

import mdconv
from test_mdconv import make_png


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
                         os.path.abspath(expected))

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

    def tearDown(self):
        mdconv.resolve_within = self._original
        shutil.rmtree(self.docdir, ignore_errors=True)

    def _force_outside(self, base, rel_path):
        """模拟 resolve_within 判定为越界（真实路径逻辑由 ResolveWithinTest 覆盖）"""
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
        mdconv.resolve_within = self._force_outside
        html, tasks = mdconv.convert_local_paths_worker(
            ('<img src="pic.png">', self.docdir, self.docdir, self.docdir, True))
        self.assertEqual(tasks, [], '越界图片不应产生复制任务')
        self.assertIn('data:image/png;base64', html)
        self.assertNotIn('src="pic.png"', html)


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
        with self.assertRaises(ValueError):
            fetcher.fetch(outside_url)

    def test_rejects_private_http(self):
        fetcher = mdconv.build_pdf_url_fetcher([self.root])
        with self.assertRaises(ValueError):
            fetcher.fetch('http://127.0.0.1:8000/x.png')

    def test_no_remote_rejects_public_http(self):
        fetcher = mdconv.build_pdf_url_fetcher(
            [self.root], allow_remote=False)
        with self.assertRaises(ValueError):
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


class LogSafetyTest(unittest.TestCase):
    """日志中的 URL 与文本要脱敏/中性化，防 CWE-532 与 CWE-117"""

    def test_redact_url_strips_credentials_and_query(self):
        self.assertEqual(
            mdconv._redact_url(
                'https://user:pass@example.com/a.png?token=secret#frag'),
            'https://example.com/a.png')

    def test_redact_url_handles_invalid(self):
        self.assertEqual(mdconv._redact_url(''), '<invalid-url>')

    def test_safe_log_text_removes_control_chars(self):
        text = mdconv._safe_log_text('line1\nline2\r\x1b[31mred')
        self.assertNotIn('\n', text)
        self.assertNotIn('\r', text)
        self.assertNotIn('\x1b', text)

    def test_safe_log_text_limits_length(self):
        self.assertEqual(len(mdconv._safe_log_text('x' * 1000, 10)), 10)


if __name__ == '__main__':
    unittest.main()
