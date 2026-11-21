"""阿里云 DNS (Alidns) 记录管理：给 IPv6 直连做 DDNS。

只用 Python 标准库（urllib + hmac-sha1 签名），不引入 aliyun-sdk，避免扩大
PyInstaller 打包体积。AccessKey 由上层从 module_config 读取（secret 后缀自动
DPAPI 加密），本模块只负责发请求。

阿里云 RPC 签名 v1：https://help.aliyun.com/zh/sdk/product-overview/rpc-mechanism
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any

_ENDPOINT = "https://alidns.aliyuncs.com/"


class AliyunDnsError(RuntimeError):
    """阿里云 DNS API 返回业务错误。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


def _percent_encode(text: str) -> str:
    """RFC3986 编码：空格为 %20，不编码未保留字符。"""
    return urllib.parse.quote(text, safe="~-_.!*'()")


def _canonical_query(params: dict[str, str]) -> str:
    pairs = sorted((_percent_encode(k), _percent_encode(v)) for k, v in params.items())
    return "&".join(f"{k}={v}" for k, v in pairs)


def _call(action: str, access_key_id: str, access_key_secret: str, **params: str) -> dict[str, Any]:
    common = {
        "Action": action,
        "Version": "2015-01-09",
        "Format": "JSON",
        "Timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "SignatureNonce": uuid.uuid4().hex,
        "AccessKeyId": access_key_id,
        "SignatureMethod": "HMAC-SHA1",
        "SignatureVersion": "1.0",
    }
    all_params = {**common, **params}
    canonical = _canonical_query(all_params)
    string_to_sign = "GET&" + _percent_encode("/") + "&" + _percent_encode(canonical)
    key = (access_key_secret + "&").encode("utf-8")
    signature = base64.b64encode(hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha1).digest()).decode("ascii")
    url = _ENDPOINT + "?" + canonical + "&Signature=" + _percent_encode(signature)
    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "selp-agent-ddns/1"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "ErrorCode" in data:
        raise AliyunDnsError(str(data.get("ErrorCode")), str(data.get("ErrorMessage", "")))
    return data


def describe_aaaa_records(
    domain: str, rr: str, access_key_id: str, access_key_secret: str,
) -> list[dict[str, Any]]:
    """查询某主机记录的 AAAA 值列表。"""
    data = _call(
        "DescribeDomainRecords", access_key_id, access_key_secret,
        DomainName=domain, RRKeyWord=rr, TypeKeyWord="AAAA", PageSize="500",
    )
    return list((data.get("DomainRecords") or {}).get("Record") or [])


def upsert_aaaa(
    domain: str, rr: str, ipv6: str, access_key_id: str, access_key_secret: str,
) -> str:
    """确保 <rr>.<domain> 的 AAAA 记录指向 ipv6，返回动作描述。

    有多条就更新第一条、删除其余（避免重复记录导致解析随机）。没有就新建。
    """
    records = describe_aaaa_records(domain, rr, access_key_id, access_key_secret)
    if not records:
        _call(
            "AddDomainRecord", access_key_id, access_key_secret,
            DomainName=domain, RR=rr, Type="AAAA", Value=ipv6, TTL="600",
        )
        return "created"
    first = records[0]
    if str(first.get("Value", "")).strip().lower() != ipv6.strip().lower():
        _call(
            "UpdateDomainRecord", access_key_id, access_key_secret,
            RecordId=str(first["RecordId"]), RR=rr, Type="AAAA", Value=ipv6, TTL="600",
        )
        action = "updated"
    else:
        action = "unchanged"
    for duplicate in records[1:]:
        _call("DeleteDomainRecord", access_key_id, access_key_secret, RecordId=str(duplicate["RecordId"]))
    return action
