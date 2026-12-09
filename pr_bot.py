#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["PyJWT[crypto]>=2.10", "requests>=2.32"]
# ///
"""以 GitHub App Bot 身分在 PR 留言或 Approve。

  ~/pr_bot.py OWNER/REPO PR編號 --body-file review.md
  ~/pr_bot.py OWNER/REPO PR編號 < review.md
  ~/pr_bot.py OWNER/REPO PR編號 --approve --body-file review.md   留言並 Approve
  ~/pr_bot.py OWNER/REPO PR編號 --model 模型名稱 --head SHA --body-file review.md   附上頁尾
  ~/pr_bot.py OWNER/REPO PR編號 --history      讀之前的 review 和回覆，不留言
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
import subprocess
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
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")  # 這些人的回覆才算數
SHA = r"[0-9a-f]{40}"
LOGIN = r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,38})"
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


def get_all(path, token, what):
    items, page = [], 1
    while True:
        batch = call("GET", f"{path}?per_page=100&page={page}", token, 200, what)
        items += batch
        if len(batch) < 100:
            return items
        page += 1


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
    return body


def github_user():
    """gh 目前登入的帳號，也就是請 AI review 的人。"""
    try:
        r = subprocess.run(["gh", "api", "user", "--jq", ".login"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        r = None
    login = r.stdout.strip() if r and r.returncode == 0 else ""
    if not re.fullmatch(LOGIN, login):
        raise BotError("抓不到 gh 登入的帳號，請先 gh auth login，或用 --requested-by 指定")
    return login


def make_body(args):
    body = read_body(args.body_file)
    if args.model:
        user = args.requested_by or github_user()
        # SHA 不加反引號，GitHub 才會變成連結；--history 也靠它找上次審查的版本
        at = f" at {args.head}" if args.head else ""
        body = f"{body.rstrip()}\n\n---\n🤖 Reviewed by `{args.model}`{at} · requested by @{user}\n"
    if len(body) > MAX_BODY:
        raise BotError(f"留言共 {len(body)} 字元，超過 GitHub 上限 {MAX_BODY}")
    return body


def is_bot(user, bot):
    return bool(user) and user["login"] == bot and user["type"] == "Bot"


def format_history(pr, comments, reviews, inline, bot):
    """Bot 自己的 review，加上有權限的人的回覆；其他人的留言不列，避免有人混進指示。"""
    entries, last = [], None
    for kind, items in (("留言", comments), ("review", reviews), ("行內留言", inline)):
        for i in items:
            mine = is_bot(i["user"], bot)
            human = bool(i["user"]) and i["user"]["type"] == "User" and i["author_association"] in TRUSTED
            if (mine or human) and (i["body"] or "").strip():
                entries.append((i.get("submitted_at") or i.get("created_at") or "", kind, mine, i))
    entries.sort(key=lambda e: e[0])

    out = []
    for when, kind, mine, i in entries:
        if mine:
            footer = re.search(rf"^🤖 Reviewed by `[^`]+` at ({SHA}) ", i["body"], re.M)
            last = footer[1] if footer else i.get("commit_id") if kind == "review" else last
        who = "Bot" if mine else f"@{i['user']['login']}"
        state = f" {i['state']}" if kind == "review" else ""
        where = f" {i['path']}:{i.get('line') or i.get('original_line') or ''}" if kind == "行內留言" else ""
        out.append(f"===== {who} {kind}{state}{where} {when}\n{i['html_url']}\n\n{i['body'].strip()}\n")

    reviewed = any(mine for _, _, mine, _ in entries)
    head = [f"目前的版本：{pr['head']['sha']}",
            f"上次審查的版本：{last or ('沒有記錄' if reviewed else '沒審過')}"]
    return "\n".join(head + [""] + out)


def run(args):
    body = None if args.check or args.history else make_body(args)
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

    token = token["token"]
    pulls, issues = f"/repos/{repo}/pulls/{args.pr}", f"/repos/{repo}/issues/{args.pr}"
    if args.history:
        bot = call("GET", "/app", app_jwt, 200, "讀取 App")["slug"] + "[bot]"
        print(format_history(pr, get_all(f"{issues}/comments", token, "讀取留言"),
                             get_all(f"{pulls}/reviews", token, "讀取 review"),
                             get_all(f"{pulls}/comments", token, "讀取行內留言"), bot))
        return 0

    if args.approve:
        review = call("POST", f"{pulls}/reviews", token, 200, "Approve", {"event": "APPROVE", "body": body})
        print(review["html_url"])
        return 0

    comment = call("POST", f"{issues}/comments", token, 201, "留言", {"body": body})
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

    def model_type(s):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._:/()\[\]-]{0,59}", s):
            raise argparse.ArgumentTypeError("模型名稱只能用英數字、空格與 ._:/()[]-，最多 60 字")
        return s

    def user_type(s):
        s = s.removeprefix("@")
        if not re.fullmatch(LOGIN, s):
            raise argparse.ArgumentTypeError("GitHub 帳號格式錯誤")
        return s

    def sha_type(s):
        if not re.fullmatch(SHA, s):
            raise argparse.ArgumentTypeError("要填完整的 40 字 commit SHA")
        return s

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("repo", type=repo_type, metavar="OWNER/REPO")
    p.add_argument("pr", type=pr_type, metavar="PR")
    p.add_argument("--body-file", metavar="FILE", help="Markdown 留言檔；省略或填 - 則讀 stdin")
    p.add_argument("--model", type=model_type, help="做 review 的 AI 模型；填了才會加頁尾")
    p.add_argument("--requested-by", type=user_type, metavar="USER", help="頁尾的請求者，預設為 gh 登入的帳號")
    p.add_argument("--head", type=sha_type, metavar="SHA", help="審查的 commit，會寫進頁尾，下次複審用")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--approve", action="store_true", help="Approve PR，並附上留言內容")
    mode.add_argument("--history", action="store_true", help="印出之前的 review 和回覆，不留言")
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
