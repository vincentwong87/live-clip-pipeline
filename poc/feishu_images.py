#!/usr/bin/env python3
"""下载飞书表商品图，构建本地缓存图库。

红线：只调读接口（drive/v1/medias/{file_token}/download）。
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
API = "https://open.feishu.cn/open-apis"
CACHE = BASE / "cache" / "feishu_img"


def main() -> int:
    recs = json.loads((BASE / "feishu_records.json").read_text(encoding="utf-8"))
    CACHE.mkdir(parents=True, exist_ok=True)

    with httpx.Client() as c:
        r = c.post(
            f"{API}/auth/v3/tenant_access_token/internal",
            json={"app_id": APP_ID, "app_secret": APP_SECRET},
            timeout=20,
        )
        r.raise_for_status()
        tok = r.json()["tenant_access_token"]
        c.headers["Authorization"] = f"Bearer {tok}"

        ok = skip = fail = 0
        index: list[dict] = []
        for rec in recs:
            f = rec["fields"]
            sku = f.get("sku")
            atts = f.get("照片") or []
            if not sku or not atts:
                skip += 1
                continue
            status = f.get("状态") or []
            for att in atts:
                ft = att["file_token"]
                # sku 与附件名都可能含 "/"（如 "101-CMC26001/CMC26002"），会破坏路径
                safe_sku = str(sku).replace("/", "_").replace("\\", "_")
                safe = att["name"].replace("/", "_").replace("\\", "_")
                dest = CACHE / f"{safe_sku}__{safe}"
                if dest.exists() and dest.stat().st_size == att.get("size", -1):
                    ok += 1
                else:
                    resp = c.get(
                        f"{API}/drive/v1/medias/{ft}/download",
                        params={"extra": f'{{"bitablePerm":{{"tableId":"tblNJUtjqq1EhAPZ"}}}}'},
                        timeout=60,
                    )
                    if resp.status_code != 200 or not resp.content:
                        print(f"  失败 {sku}: http={resp.status_code} {resp.text[:80]}", flush=True)
                        fail += 1
                        continue
                    dest.write_bytes(resp.content)
                    ok += 1
                index.append({
                    "sku": sku,
                    "file": dest.name,
                    "status": status,
                    "name": f.get("商品名"),
                    "category": f.get("品类"),
                })
        print(f"下载完成: ok={ok} skip={skip} fail={fail}", flush=True)

    (BASE / "gallery_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"索引落盘: {len(index)} 条 -> {BASE / 'gallery_index.json'}", flush=True)
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
