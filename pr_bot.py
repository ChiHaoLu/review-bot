#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["PyJWT[crypto]>=2.10", "requests>=2.32"]
# ///
"""以 GitHub App Bot 身分在 PR 留言或 Approve。

  ~/pr_bot.py OWNER/REPO PR編號 --body-file review.md
  ~/pr_bot.py OWNER/REPO PR編號 < review.md
  ~/pr_bot.py OWNER/REPO PR編號 --approve --body-file review.md   留言並 Approve
  ~/pr_bot.py OWNER/REPO PR編號 --check        只驗證憑證與 PR，不留言

設定（環境變數優先，其次 ~/.config/pr-bot/config.json）：
  PR_BOT_PEM_PATH         pem_path          預設 ~/.config/pr-bot/private-key.pem
  PR_BOT_INSTALLATION_ID  installation_id   不填則依 repo 自動查詢
  PR_BOT_CLIENT_ID        client_id         JWT 的 iss，也可填 App ID
"""

import argparse
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

import jwt
import requests

API = "https://api.github.com"
CONFIG_DIR = Path.home() / ".config" / "pr-bot"
DEFAULTS = {
    "client_id": "",
    "pem_path": str(CONFIG_DIR / "private-key.pem"),
    "installation_id": "",
}
MAX_BODY = 65536  # GitHub 單則留言上限


class BotError(Exception):
    pass


def load_config():
    config = dict(DEFAULTS)
    path = CONFIG_DIR / "config.json"
    if path.exists():
        try:
            config.update(json.loads(path.read_text(encoding="utf-8")))
        except ValueError as e:
            raise BotError(f"設定檔格式錯誤 {path}：{e}")
    for key in DEFAULTS:
        value = os.environ.get(f"PR_BOT_{key.upper()}")
        if value:
            config[key] = value
    return config


def make_jwt(config):
    if not config["client_id"]:
        raise BotError(f"尚未設定 client_id，請寫入 {CONFIG_DIR / 'config.json'}")
    pem = Path(config["pem_path"]).expanduser()
    try:
        key = pem.read_bytes()
        mode = pem.stat().st_mode
    except OSError as e:
        raise BotError(f"讀不到私鑰 {pem}：{e.strerror}")
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        print(f"警告：私鑰權限過寬，建議執行 chmod 600 {pem}", file=sys.stderr)
    now = int(time.time())
    # iat 往前 60 秒以容忍時鐘誤差，總有效期 10 分鐘（GitHub 上限）
    payload = {"iat": now - 60, "exp": now + 540, "iss": str(config["client_id"])}
    try:
        return jwt.encode(payload, key, algorithm="RS256")
    except (ValueError, TypeError, AttributeError, jwt.PyJWTError):
        raise BotError(f"{pem} 不是有效的 RSA 私鑰")


def call(method, path, token, expect, what, body=None):
    try:
        r = requests.request(
            method, API + path, json=body, timeout=30,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "pr-bot",
            },
        )
    except requests.RequestException as e:
        hint = "；留言可能已送出，重試前請先看一下 PR" if path.endswith(("/comments", "/reviews")) else ""
        raise BotError(f"{what}失敗，連線錯誤：{e}{hint}")
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != expect:
        message = data.get("message", "") if isinstance(data, dict) else ""
        hint = {
            401: "（請檢查私鑰與 Client ID 是否屬於同一個 App）",
            403: "（請檢查 App 是否有 Pull requests: Read and write 權限）",
            404: "（請檢查 App 是否已安裝到這個 repo，以及 repo 與 PR 編號是否正確）",
        }.get(r.status_code, "")
        raise BotError(f"{what}失敗，HTTP {r.status_code} {message}{hint}")
    return data


def read_body(body_file):
    if body_file and body_file != "-":
        try:
            body = Path(body_file).expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise BotError(f"讀不到留言檔 {body_file}：{e}")
    else:
        if sys.stdin.isatty():
            raise BotError("請用 --body-file 或 stdin 提供留言內容")
        body = sys.stdin.buffer.read().decode("utf-8")
    if not body.strip():
        raise BotError("留言內容是空的")
    if len(body) > MAX_BODY:
        raise BotError(f"留言共 {len(body)} 字元，超過 GitHub 上限 {MAX_BODY}")
    return body


def run(args):
    body = None if args.check else read_body(args.body_file)
    config = load_config()
    app_jwt = make_jwt(config)
    repo = args.repo

    inst = config["installation_id"]
    if not inst:
        inst = call("GET", f"/repos/{repo}/installation", app_jwt, 200, "查詢 Installation ID")["id"]
    # Token 只授權給這個 repo
    token = call("POST", f"/app/installations/{inst}/access_tokens", app_jwt, 201,
                 "換取 Installation Token", {"repositories": [repo.split("/")[1]]})
    perms = token.get("permissions", {})

    # 確認編號真的是 PR，避免誤留到 Issue
    pr = call("GET", f"/repos/{repo}/pulls/{args.pr}", token["token"], 200, "讀取 PR")
    if args.check:
        can_write = "write" in (perms.get("pull_requests"), perms.get("issues"))
        print(f"PR：{pr['title']}\nInstallation ID：{inst}\n留言權限：{'有' if can_write else '沒有'}")
        return 0 if can_write else 1

    if args.approve:
        review = call("POST", f"/repos/{repo}/pulls/{args.pr}/reviews", token["token"], 200,
                      "Approve", {"event": "APPROVE", "body": body})
        print(review["html_url"])
        return 0

    comment = call("POST", f"/repos/{repo}/issues/{args.pr}/comments", token["token"], 201,
                   "留言", {"body": body})
    print(comment["html_url"])
    return 0


def parse_args(argv=None):
    def repo_type(s):
        if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", s):
            raise argparse.ArgumentTypeError("格式應為 owner/repo")
        return s

    def pr_type(s):
        if not re.fullmatch(r"[1-9][0-9]*", s):
            raise argparse.ArgumentTypeError("PR 編號應為正整數")
        return int(s)

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repo", type=repo_type, metavar="OWNER/REPO")
    p.add_argument("pr", type=pr_type, metavar="PR")
    p.add_argument("--body-file", metavar="FILE", help="Markdown 留言檔；省略或填 - 則讀 stdin")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--approve", action="store_true", help="Approve PR，並附上留言內容")
    mode.add_argument("--check", action="store_true", help="只驗證，不留言")
    return p.parse_args(argv)


def main():
    try:
        return run(parse_args())
    except BotError as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
