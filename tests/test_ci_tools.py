#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CI 校验器下载产物的 SHA-256 固定逻辑

两个脚本仍从上游地址下载，但安装包与解包后的 CLI jar 都对照常量校验；
版本升级时必须同步更新常量，否则 CI 会失败而不是执行新内容。
"""

import hashlib
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import epubcheck_cli
import verapdf_cli


class VerifySha256Test(unittest.TestCase):
    """verify_sha256 接受匹配值，拒绝并删除不匹配的缓存"""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix='mdconv-hash-')

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_file(self, data=b'mdconv-audit'):
        with tempfile.NamedTemporaryFile(
                mode='wb', dir=self.tmpdir, delete=False) as f:
            f.write(data)
            return f.name

    def test_matching_hash_accepted(self):
        digest = hashlib.sha256(b'mdconv-audit').hexdigest()
        for module in (epubcheck_cli, verapdf_cli):
            path = self._make_file()
            module.verify_sha256(path, digest, 'artifact')
            self.assertTrue(os.path.exists(path))

    def test_mismatch_raises_and_removes(self):
        for module in (epubcheck_cli, verapdf_cli):
            path = self._make_file()
            with self.assertRaises(RuntimeError):
                module.verify_sha256(path, '0' * 64, 'artifact')
            self.assertFalse(os.path.exists(path), '不匹配的缓存应被删除')

    def test_sha256_rejects_oversized_file(self):
        for module in (epubcheck_cli, verapdf_cli):
            path = self._make_file()
            fd = os.open(path, os.O_RDWR)
            try:
                os.ftruncate(fd, module.MAX_VERIFY_BYTES + 1)
            finally:
                os.close(fd)
            with self.assertRaises(RuntimeError):
                module.sha256_file(path)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), '当前平台没有 mkfifo')
    def test_sha256_rejects_fifo(self):
        path = os.path.join(self.tmpdir, 'pipe')
        os.mkfifo(path)
        for module in (epubcheck_cli, verapdf_cli):
            with self.assertRaises(RuntimeError):
                module.sha256_file(path)

    def test_pinned_hashes_are_sha256(self):
        values = (
            verapdf_cli.INSTALLER_SHA256,
            verapdf_cli.CLI_JAR_SHA256,
            epubcheck_cli.EPUBCHECK_ZIP_SHA256,
            epubcheck_cli.EPUBCHECK_JAR_SHA256,
        )
        for value in values:
            self.assertRegex(value, r'^[0-9a-f]{64}$')

    def test_pinned_hashes_match_provided_artifacts(self):
        """提供本地制品时逐一核对固定值；CI 的校验器运行本身也会强制校验"""
        checks = (
            ('VERAPDF_INSTALLER_PATH', verapdf_cli.INSTALLER_SHA256),
            ('VERAPDF_JAR_PATH', verapdf_cli.CLI_JAR_SHA256),
            ('EPUBCHECK_ZIP_PATH', epubcheck_cli.EPUBCHECK_ZIP_SHA256),
            ('EPUBCHECK_JAR_PATH', epubcheck_cli.EPUBCHECK_JAR_SHA256),
        )
        provided = [
            (os.environ[key], expected)
            for key, expected in checks if os.environ.get(key)
        ]
        if not provided:
            self.skipTest('未提供本地制品路径')
        for path, expected in provided:
            self.assertEqual(epubcheck_cli.sha256_file(path), expected,
                             f'固定摘要与实际制品不一致: {path}')


if __name__ == '__main__':
    unittest.main()
