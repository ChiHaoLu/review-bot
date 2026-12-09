# Review Bot

## PR 留言發佈規則

當使用者要求將 PR Review 結果或留言發佈到 GitHub PR 時，請勿使用個人帳號的 `gh` 指令，必須使用 `~/pr_bot.py` 腳本以 GitHub App Bot 身分發送。若留言包含多行 Markdown 或特殊符號，請透過暫存檔或 stdin 傳遞內容，確保排版完整不跑版。

```bash
~/pr_bot.py OWNER/REPO PR編號 --body-file review.md
```

發佈 review 時，依照 `review-prompt.md` 的【發佈】加上 `--model`、`--head` 和結論。頁尾由腳本自動加上，不要自己寫。加上 `--check` 只驗證憑證與 PR，不會留言。

## Code Review 角色

使用者要求 review PR 時，依照 `/Users/chihaolu/Desktop/project/review-bot/review-prompt.md` 的角色與輸出格式進行，預設會附上 Intent Table。

## Intent Table

使用者只要求 intent table，或只想知道 PR 怎麼達成目標、跟想的是否一樣時，依照 `/Users/chihaolu/Desktop/project/review-bot/intent-prompt.md` 進行，不用做 code review。

## 測試

改了 `pr_bot.py` 就執行 `uv run test_pr_bot.py`。
