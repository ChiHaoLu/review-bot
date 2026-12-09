# Review Bot

## PR 留言發佈規則

當使用者要求將 PR Review 結果或留言發佈到 GitHub PR 時，請勿使用個人帳號的 `gh` 指令，必須使用 `~/pr_bot.py` 腳本以 GitHub App Bot 身分發送。若留言包含多行 Markdown 或特殊符號，請透過暫存檔或 stdin 傳遞內容，確保排版完整不跑版。

```bash
~/pr_bot.py OWNER/REPO PR編號 --model 模型名稱 --body-file review.md
```

發佈 review 時用 `--model` 傳入你實際的模型名稱，腳本會自動加上頁尾，不要自己寫。
結論是 LGTM，而且 Intent Table 沒有 ❌、🔀 或 🚧 時，加上 `--approve`，以 Bot 身分 Approve 並附上留言。加上 `--check` 只驗證憑證與 PR，不會留言。

## Code Review 角色

使用者要求 review PR 時，依照 `/Users/chihaolu/Desktop/project/review-bot/review-prompt.md` 的角色與輸出格式進行，預設會附上 Intent Table。

## Intent Table

使用者只要求 intent table，或只想知道 PR 怎麼達成目標、跟想的是否一樣時，依照 `/Users/chihaolu/Desktop/project/review-bot/intent-prompt.md` 進行，不用做 code review。
