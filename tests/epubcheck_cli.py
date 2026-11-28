#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载 EPUBCheck 并对给定 EPUB 执行合规校验（CI 与本地复检共用）。

EPUBCheck 是 W3C 官方的 EPUB 一致性检查器，zip 发行包从 GitHub Releases
下载并缓存；文本/XML 报告中出现 error 级问题即以非零码退出，warning 放行。

用法：python tests/epubcheck_cli.py <epub路径> [--severity warning]
"""

import argparse
import hashlib
import http.client
import os
import shutil
import stat
import subprocess
import sys
import time
from urllib.parse import urlparse
import zipfile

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
# 校验缓存前的体积上限；发行包约 32MB、jar 约 1.2MB
MAX_VERIFY_BYTES = 128 * 1024 * 1024


def cache_dir():
    """发行包与解压结果缓存到用户缓存目录（0700）

    避免共享临时目录被同机其他用户预置符号链接/FIFO；CI 可用
    EPUBCHECK_CACHE 指向自己的工作区缓存。
    """
    d = os.environ.get('EPUBCHECK_CACHE') or os.path.join(
        os.path.expanduser('~'), '.cache', 'epubcheck')
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.path.islink(d) or not os.path.isdir(d):
        raise RuntimeError(f'EPUBCheck 缓存目录不可用: {d}')
    return d


def sha256_file(path):
    """流式计算文件 SHA-256；拒绝非普通文件与超限文件"""
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f'缓存不是普通文件: {path}')
    if info.st_size > MAX_VERIFY_BYTES:
        raise RuntimeError(
            f'缓存文件超过 {MAX_VERIFY_BYTES} 字节上限: {path}')
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path, expected, label):
    """校验固定版本的 SHA-256；不匹配时删除缓存并中止"""
    actual = sha256_file(path)
    if actual.lower() != expected.lower():
        try:
            os.remove(path)
        except OSError:
            pass
        raise RuntimeError(
            f'{label} SHA-256 不匹配: {actual} != {expected}')


def _open_write(path, mode='w', encoding='utf-8'):
    """以最小权限写缓存文件（统一经 os.open 封装）"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    flags |= getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(path, flags, 0o600)
    if 'b' in mode:
        return os.fdopen(fd, mode)
    return os.fdopen(fd, mode, encoding=encoding)


def _download(url, dest):
    """固定主机 HTTPS 下载：证书校验主机名，最多 3 次重定向且只允许可信域名"""
    allowed_hosts = {
        'github.com',
        'objects.githubusercontent.com',
        'release-assets.githubusercontent.com',
    }
    parsed = urlparse(url)
    host, path = parsed.hostname, parsed.path
    if parsed.scheme != 'https' or host not in allowed_hosts:
        raise RuntimeError(f'下载地址不在允许范围: {url}')
    for _ in range(4):
        conn = http.client.HTTPSConnection(
            host, parsed.port or 443, timeout=1200)
        try:
            conn.request('GET', path)
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader('Location')
                if not location:
                    raise RuntimeError('重定向缺少 Location')
                target = urlparse(location)
                if (target.scheme != 'https'
                        or target.hostname not in allowed_hosts):
                    raise RuntimeError(f'重定向目标不在允许范围: {location}')
                host = target.hostname
                path = target.path or '/'
                if target.query:
                    path += '?' + target.query
                continue
            if resp.status != 200:
                raise OSError(f'HTTP {resp.status}')
            with _open_write(dest, 'wb') as f:
                shutil.copyfileobj(resp, f)
            return
        finally:
            conn.close()
    raise RuntimeError('重定向次数过多')


def ensure_epubcheck():
    """下载并解压发行包，返回 epubcheck.jar 的路径"""
    root = cache_dir()
    jar = os.path.join(root, 'epubcheck-' + EPUBCHECK_VERSION,
                       'epubcheck.jar')
    if os.path.exists(jar):
        verify_sha256(jar, EPUBCHECK_JAR_SHA256, 'EPUBCheck jar')
        return jar
    dest = os.path.join(root, 'epubcheck-' + EPUBCHECK_VERSION + '.zip')
    if not (os.path.exists(dest) and os.path.getsize(dest) > 1024 * 1024):
        print('Downloading', RELEASE_URL, flush=True)
        tmp = dest + '.part'
        last_err = None
        for attempt in range(3):
            try:
                _download(RELEASE_URL, tmp)
                os.replace(tmp, dest)
                break
            except OSError as err:
                last_err = err
                print('Download attempt %d failed: %s' % (attempt + 1, err),
                      flush=True)
                time.sleep(5)
        else:
            raise RuntimeError('EPUBCheck 下载失败: %s' % last_err)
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
