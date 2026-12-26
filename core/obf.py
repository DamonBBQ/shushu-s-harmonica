"""轻量常量混淆：避免激活地址、客户端签名密钥等明文常量被 strings 工具直接检出。

仅用于提高静态分析成本，不承担密码学保密职责（真正的安全边界仍是 RSA 私钥与云端绑定）。
"""
from __future__ import annotations

import base64

_MASK = bytes((0x5A, 0x3C, 0x91, 0x27, 0xE4, 0x6B, 0xA8, 0x1F))


def decode(encoded: str) -> str:
    """还原被 hide() 混淆过的常量。"""
    raw = base64.b64decode(encoded.encode('ascii'))
    return bytes(b ^ _MASK[i % len(_MASK)] for i, b in enumerate(raw)).decode('utf-8')


def hide(text: str) -> str:
    """把常量编码为混淆字符串（供生成代码/配置时使用）。"""
    raw = text.encode('utf-8')
    return base64.b64encode(bytes(b ^ _MASK[i % len(_MASK)] for i, b in enumerate(raw))).decode('ascii')
