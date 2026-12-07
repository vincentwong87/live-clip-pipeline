#!/usr/bin/env python3
"""从飞书多维表格只读拉取「已上架」SKU 清单与商品图。

红线：只调读接口。绝不复用历史脚本的 write_records / upload_media。
凭据从同目录 .env 读取，不硬编码、不打印。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

BASE = Path(__file__).parent
ENV = dict(
    line.split("=", 1)
    for line in (BASE / ".env").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#") and "=" in line
)
APP_ID = ENV["FEISHU_APP_ID"].strip()
APP_SECRET = ENV["FEISHU_APP_SECRET"].strip()
APP_TOKEN = "Aet0bN2iQaes0BsbjX1cOzNMnT1"
TABLE = "tblNJUtjqq1EhAPZ"
API = "https://open.feishu.cn/open-apis"


def tenant_token(c: httpx.Client) -> str:
    r = c.post(
        f"{API}/auth/v3/tenant_access_token/internal",
        json={"app_id": APP_ID, "app_secret": APP_SECRET},
        timeout=20,
    )
    r.raise_for_status()
    body = r.json()
    if body.get("code") != 0:
        raise RuntimeError(f"取 token 失败: code={body.get('code')} msg={body.get('msg')}")
    return body["tenant_access_token"]


def list_records(c: httpx.Client) -> list[dict]:
    out: list[dict] = []
    page: str | None = None
    while True:
        params: dict[str, object] = {"page_size": 100}
        if page:
            params["page_token"] = page
        r = c.get(
            f"{API}/bitable/v1/apps/{APP_TOKEN}/tables/{TABLE}/records",
            params=params,
            timeout=30,
        )
        r.raise_for_status()
        body = r.json()
        if body.get("code") != 0:
            raise RuntimeError(f"读记录失败: code={body.get('code')} msg={body.get('msg')}")
        data = body["data"]
        out.extend(data.get("items", []))
        if not data.get("has_more"):
            break
        page = data.get("page_token")
    return out


def main() -> int:
    with httpx.Client() as c:
        tok = tenant_token(c)
        print("token ok", flush=True)
        c.headers["Authorization"] = f"Bearer {tok}"

        fields = c.get(
            f"{API}/bitable/v1/apps/{APP_TOKEN}/tables/{TABLE}/fields", timeout=30
        ).json()
        if fields.get("code") != 0:
            raise RuntimeError(f"读字段失败: {fields.get('msg')}")
        print("\n=== 字段清单 ===", flush=True)
        for f in fields["data"]["items"]:
            print(f"  {f['field_name']:<18s} type={f['type']}", flush=True)

        recs = list_records(c)
        print(f"\n=== 记录总数: {len(recs)} ===", flush=True)
        if recs:
            print("首条字段样例:", flush=True)
            for k, v in recs[0]["fields"].items():
                s = json.dumps(v, ensure_ascii=False)
                print(f"  {k}: {s[:120]}", flush=True)

        (BASE / "feishu_records.json").write_text(
            json.dumps(recs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n落盘: {BASE / 'feishu_records.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
