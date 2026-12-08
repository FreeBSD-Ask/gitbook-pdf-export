#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""veraPDF/EPUBCheck 校验脚本共用的缓存、摘要与下载工具

两个脚本原先各自复制了同一套实现，SonarCloud 新代码重复率因此超阈值；
集中到这里后，缓存目录、文件权限、大小上限、跨进程锁与固定主机下载
只有一份实现。
"""

import contextlib
import hashlib
import http.client
import os
import stat
import time
from urllib.parse import urlparse

# 校验缓存前的体积上限；veraPDF 安装包约 33MB、EPUBCheck zip 约 32MB
MAX_VERIFY_BYTES = 128 * 1024 * 1024


class DownloadTooLarge(RuntimeError):
    """下载体积超过上限；调用方不应重试（避免反复下载近 128 MiB）"""


def open_write(path, mode='w', encoding='utf-8'):
    """以最小权限写缓存文件；O_NOFOLLOW 防止预置符号链接被跟随"""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    flags |= getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(path, flags, 0o600)
    if 'b' in mode:
        return os.fdopen(fd, mode)
    return os.fdopen(fd, mode, encoding=encoding)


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


def cache_dir(name, env_name):
    """用户缓存目录（0700），可用环境变量覆盖；拒绝符号链接根"""
    d = os.environ.get(env_name) or os.path.join(
        os.path.expanduser('~'), '.cache', name)
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.path.islink(d) or not os.path.isdir(d):
        raise RuntimeError(f'缓存目录不可用: {d}')
    return d


@contextlib.contextmanager
def cache_lock(root, name='.lock', timeout=120):
    """跨进程缓存锁；进程崩溃遗留超过 10 分钟的锁视为过期"""
    path = os.path.join(root, name)
    deadline = time.time() + timeout
    fd = None
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) > 600:
                    os.remove(path)
                    continue
            except OSError:
                pass
            if time.time() > deadline:
                raise RuntimeError(f'等待缓存锁超时: {path}')
            time.sleep(0.2)
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)
            try:
                os.remove(path)
            except OSError:
                pass


def download_fixed_host(url, dest, allowed_hosts, timeout=1200,
                        max_redirects=3):
    """固定主机 HTTPS 下载：证书校验主机名，重定向只允许白名单域名"""
    parsed = urlparse(url)
    host, path = parsed.hostname, parsed.path
    if parsed.scheme != 'https' or host not in allowed_hosts:
        raise RuntimeError(f'下载地址不在允许范围: {url}')
    for _ in range(max_redirects + 1):
        conn = http.client.HTTPSConnection(
            host, parsed.port or 443, timeout=timeout)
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
            # 边下边计数：固定 SHA-256 只能事后校验，先限制落盘体积，
            # 避免被替换/异常的上游用无限流写满磁盘
            created = False
            written = 0
            try:
                with open_write(dest, 'wb') as f:
                    created = True
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_VERIFY_BYTES:
                            raise DownloadTooLarge(
                                f'下载超过 {MAX_VERIFY_BYTES} 字节上限')
                        f.write(chunk)
            except BaseException:
                # 仅当本次尝试创建/截断了目标时才删除半成品，
                # 否则调用方原有的文件会被误删
                if created:
                    try:
                        os.remove(dest)
                    except OSError:
                        pass
                raise
            return
        finally:
            conn.close()
    raise RuntimeError('重定向次数过多')
