#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载 EPUBCheck 并对给定 EPUB 执行合规校验（CI 与本地复检共用）。

EPUBCheck 是 W3C 官方的 EPUB 一致性检查器，zip 发行包从 GitHub Releases
下载并缓存；文本/XML 报告中出现 error 级问题即以非零码退出，warning 放行。

用法：python tests/epubcheck_cli.py <epub路径> [--severity warning]
"""

import argparse
import os
import subprocess
import sys
import time
import zipfile

from verifier_common import (
    MAX_VERIFY_BYTES,
    cache_dir,
    cache_lock,
    download_fixed_host,
    open_write,
    sha256_file,
    verify_sha256,
)

EPUBCHECK_VERSION = '5.2.1'
# 完整 URL 直接写成字面量：静态扫描可确认协议与主机，不经过运行时拼接
RELEASE_URL = ('https://github.com/w3c/epubcheck/releases/download/'
               'v5.2.1/epubcheck-5.2.1.zip')
# 发行包与解包出的 epubcheck.jar 的 SHA-256：2026-11-28 从固定版本完整
# 下载后计算。升级 EPUBCHECK_VERSION 时必须同时更新两个值；校验失败即
# 删除缓存并中止，避免执行被替换的 jar。
EPUBCHECK_ZIP_SHA256 = (
    '0532f6291faa2bb729dd253f958868a2a57dbd2c32f881a97c7c980c5940309e')
EPUBCHECK_JAR_SHA256 = (
    '11221853fa244592845210df9b6ce401f516aeae3775a3c086e29fbe41832837')
# GitHub Release 资产会 302 到以下对象存储域名
ALLOWED_HOSTS = {
    'github.com',
    'objects.githubusercontent.com',
    'release-assets.githubusercontent.com',
}


def cache_root():
    """发行包、解压结果与锁共用的用户缓存目录（0700）"""
    return cache_dir('epubcheck', 'EPUBCHECK_CACHE')


def download_release(dest):
    """下载发行包，失败时重试两次"""
    print('Downloading', RELEASE_URL, flush=True)
    tmp = dest + '.part' + str(os.getpid())
    last_err = None
    for attempt in range(3):
        try:
            download_fixed_host(RELEASE_URL, tmp, ALLOWED_HOSTS, timeout=1200)
            os.replace(tmp, dest)
            break
        except OSError as err:
            last_err = err
            print('Download attempt %d failed: %s' % (attempt + 1, err),
                  flush=True)
            time.sleep(5)
    else:
        raise RuntimeError('EPUBCheck 下载失败: %s' % last_err)


def ensure_epubcheck():
    """下载并解压发行包，返回 epubcheck.jar 的路径"""
    root = cache_root()
    jar = os.path.join(
        root, 'epubcheck-' + EPUBCHECK_VERSION, 'epubcheck.jar')
    with cache_lock(root):
        if os.path.exists(jar):
            try:
                verify_sha256(jar, EPUBCHECK_JAR_SHA256, 'EPUBCheck jar')
                return jar
            except RuntimeError:
                pass  # 上次解压中断/被替换，重新从已验证的 zip 解压
        dest = os.path.join(
            root, 'epubcheck-' + EPUBCHECK_VERSION + '.zip')
        if not (os.path.exists(dest) and os.path.getsize(dest) > 1024 * 1024):
            download_release(dest)
        verify_sha256(dest, EPUBCHECK_ZIP_SHA256, 'EPUBCheck 发行包')
        with zipfile.ZipFile(dest) as z:
            # extractall 会剥离绝对路径与 .. 段（Python 3.6.2+），不会写出缓存目录
            z.extractall(root)
        if not os.path.exists(jar):
            raise RuntimeError('解压后未找到 epubcheck.jar，缓存目录: ' + root)
        verify_sha256(jar, EPUBCHECK_JAR_SHA256, 'EPUBCheck jar')
    return jar


def validate(epub_path, severity='error'):
    """运行 EPUBCheck；error 级问题返回 1，warning 仅在显式要求时计入

    发行 zip 中的 epubcheck.jar 是含依赖的 fat jar，官方脚本即
    java -jar 方式启动。EPUBCheck 无 --severity 选项：默认遇 error/fatal
    以退出码 1 结束，--failonwarnings 会让 warning 也计入退出码。
    """
    jar = ensure_epubcheck()
    cmd = ['java', '-jar', jar]
    if severity == 'warning':
        cmd.append('--failonwarnings')
    cmd.append(os.path.abspath(epub_path))
    # codeql[py/command-line-injection] 列表参数直调本地 java，无 shell 参与
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=1200)
    report = (proc.stdout or '') + (proc.stderr or '')
    print(report, flush=True)
    if proc.returncode != 0:
        print('EPUB 校验未通过 (' + epub_path + ')', file=sys.stderr)
        return 1
    print('EPUB 校验通过 (' + epub_path + ')')
    return 0


def main():
    parser = argparse.ArgumentParser(
        description='对给定 EPUB 执行 EPUBCheck 校验')
    parser.add_argument('epub', help='待校验的 EPUB 文件路径')
    parser.add_argument('--severity', default='error',
                        help='计入退出码的最低级别（默认 error）')
    args = parser.parse_args()
    sys.exit(validate(args.epub, args.severity))


if __name__ == '__main__':
    main()
