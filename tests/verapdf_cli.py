#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载 veraPDF CLI 并对给定 PDF 执行 PDF/A 校验（CI 与本地复检共用）。

安装包从 software.verapdf.org 下载（固定版本，保证校验结果可复现），
缓存到系统临时目录后从中提取 CLI fat jar，再以 -f 指定的 flavour 校验；
文本报告首行为 PASSED/FAILED，不合规时以非零码退出。

用法：python tests/verapdf_cli.py <pdf路径> [-f 4]
"""

import argparse
import hashlib
import http.client
import io
import os
import shutil
import stat
import subprocess
import sys
import time
from urllib.parse import urlparse
import zipfile

# 固定版本号：/rel 指向最新版会随上游发版漂移，导致校验结果不可复现
VERAPDF_VERSION = '1.30.4'
# 完整 URL 直接写成字面量：静态扫描可确认协议与主机，不经过运行时拼接
INSTALLER_URL = ('https://software.verapdf.org/releases/1.30/'
                 'verapdf-greenfield-1.30.4-installer.zip')
# 安装包与提取出的 CLI jar 的 SHA-256：2026-11-28 从上述固定版本完整下载后
# 计算。升级 VERAPDF_VERSION 时必须同时更新两个值；校验失败即删除缓存并
# 中止，避免执行被替换/劫持的 jar。
INSTALLER_SHA256 = (
    '04415ef3f149526a3048b9889723e81320ddf013bd891bcc7f0f297f3eadcc23')
CLI_JAR_SHA256 = (
    '63495072bc237db570717e8c016be27eb59bb943a3208e449824abbd214ac82f')
# 校验缓存前的体积上限；安装包约 33MB、CLI jar 约 16MB
MAX_VERIFY_BYTES = 128 * 1024 * 1024
# 安装器为 IzPack 结构，CLI fat jar 位于 resources/packs/pack-veraPDF CLI
CLI_PACK_SUFFIX = 'pack-veraPDF CLI'
CLI_MAIN_CLASS = 'org.verapdf.apps.GreenfieldCliWrapper'


def cache_dir():
    """安装包与提取出的 jar 统一缓存复用

    默认放在用户缓存目录（0700），避免共享临时目录被同机其他用户预置
    符号链接/FIFO；CI 通过 VERAPDF_CLI_CACHE 指向工作区内的持久路径。
    """
    d = os.environ.get('VERAPDF_CLI_CACHE') or os.path.join(
        os.path.expanduser('~'), '.cache', 'verapdf-cli')
    # codeql[py/path-injection] 缓存目录由 VERAPDF_CLI_CACHE 或用户缓存目录确定
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.path.islink(d) or not os.path.isdir(d):
        raise RuntimeError(f'veraPDF 缓存目录不可用: {d}')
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
    parsed = urlparse(url)
    allowed_hosts = {'software.verapdf.org'}
    host, path = parsed.hostname, parsed.path
    if parsed.scheme != 'https' or host not in allowed_hosts:
        raise RuntimeError(f'下载地址不在允许范围: {url}')
    for _ in range(4):
        conn = http.client.HTTPSConnection(
            host, parsed.port or 443, timeout=1800)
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


def download_installer(dest):
    """下载安装包，失败时重试两次"""
    print('Downloading', INSTALLER_URL, flush=True)
    tmp = dest + '.part'
    last_err = None
    for attempt in range(3):
        try:
            # codeql[py/path-injection] 缓存目录由 VERAPDF_CLI_CACHE 或系统临时目录确定
            _download(INSTALLER_URL, tmp)
            # codeql[py/path-injection] 缓存目录由 VERAPDF_CLI_CACHE 或系统临时目录确定
            os.replace(tmp, dest)
            print('Installer saved to', dest, flush=True)
            return
        except OSError as err:
            last_err = err
            print('Download attempt %d failed: %s' % (attempt + 1, err),
                  flush=True)
            time.sleep(5)
    raise RuntimeError('安装包下载失败: %s' % last_err)


def ensure_installer():
    path = os.path.join(cache_dir(), 'verapdf-installer-' + VERAPDF_VERSION + '.zip')
    # codeql[py/path-injection] 缓存目录由 VERAPDF_CLI_CACHE 或系统临时目录确定
    if not (os.path.exists(path) and os.path.getsize(path) > 1024 * 1024):
        download_installer(path)
    verify_sha256(path, INSTALLER_SHA256, 'veraPDF 安装包')
    return path


def ensure_cli_jar(installer):
    """从安装包提取 CLI fat jar，提取结果同样缓存复用

    安装包有两种形态：早期版本直接以 IzPack 结构把 pack 放在
    resources/packs/ 下；1.30 起是引导包（verapdf-install 脚本 +
    verapdf-izpack-installer-*.jar），真正的 pack 在内层 jar 中。
    """
    jar = os.path.join(cache_dir(), 'verapdf-cli-' + VERAPDF_VERSION + '.jar')
    # codeql[py/path-injection] 缓存目录由 VERAPDF_CLI_CACHE 或系统临时目录确定
    if os.path.exists(jar) and os.path.getsize(jar) > 1024 * 1024:
        verify_sha256(jar, CLI_JAR_SHA256, 'veraPDF CLI jar')
        return jar
    print('Extracting CLI jar from', installer, flush=True)
    with zipfile.ZipFile(installer) as outer:
        names = outer.namelist()
        packs = [n for n in names if n.endswith(CLI_PACK_SUFFIX)]
        if packs:
            data = outer.read(packs[0])
        else:
            inner_jars = [n for n in names if n.endswith('.jar')]
            if not inner_jars:
                raise RuntimeError('安装包结构无法识别，含有的条目: '
                                   + ', '.join(names[:10]))
            with zipfile.ZipFile(io.BytesIO(outer.read(inner_jars[0]))) as iz:
                packs = [n for n in iz.namelist()
                         if n.endswith(CLI_PACK_SUFFIX)]
                if packs:
                    data = iz.read(packs[0])
                else:
                    # 兜底：pack 路径名随版本可能调整，CLI pack 是内层唯一的
                    # 大体积条目（其它条目都是安装器自身的 class/资源）
                    infos = sorted(iz.infolist(),
                                   key=lambda i: i.file_size, reverse=True)
                    if infos and infos[0].file_size > 1024 * 1024:
                        data = iz.read(infos[0])
                    else:
                        raise RuntimeError('安装器内未找到 CLI 包，含有的条目: '
                                           + ', '.join(iz.namelist()[:30]))
    # codeql[py/path-injection] 缓存目录由 VERAPDF_CLI_CACHE 或系统临时目录确定
    with _open_write(jar + '.part', 'wb') as f:
        f.write(data)
    os.replace(jar + '.part', jar)
    verify_sha256(jar, CLI_JAR_SHA256, 'veraPDF CLI jar')
    print('CLI jar saved to', jar, flush=True)
    return jar


def validate(pdf_path, flavour, jar):
    """运行 veraPDF 并按文本报告首行判定合规性

    文本报告首行为 PASS / FAIL（旧版为 PASSED），后接文件路径与 flavour。
    """
    cmd = ['java', '-cp', jar, CLI_MAIN_CLASS,
           '-f', flavour, '--format', 'text', os.path.abspath(pdf_path)]
    # codeql[py/command-line-injection] 列表参数直调本地 java，无 shell 参与
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', timeout=900)
    report = (proc.stdout or '') + (proc.stderr or '')
    print(report, flush=True)
    lines = [ln for ln in report.splitlines() if ln.strip()]
    first = lines[0] if lines else ''
    verdict = first.split()[0] if first else ''
    if verdict not in ('PASS', 'PASSED'):
        print('PDF/A-' + flavour + ' 校验未通过: ' + first, file=sys.stderr)
        return 1
    print('PDF/A-' + flavour + ' 校验通过 (' + pdf_path + ')')
    return 0


def main():
    parser = argparse.ArgumentParser(
        description='对给定 PDF 执行 veraPDF PDF/A 校验')
    parser.add_argument('pdf', help='待校验的 PDF 文件路径')
    parser.add_argument('-f', '--flavour', default='4',
                        help='校验 flavour（默认 4，即基础 PDF/A-4）')
    args = parser.parse_args()

    installer = ensure_installer()
    jar = ensure_cli_jar(installer)
    sys.exit(validate(args.pdf, args.flavour, jar))


if __name__ == '__main__':
    main()
