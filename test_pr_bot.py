#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["PyJWT[crypto]>=2.10", "requests>=2.32"]
# ///
"""pr_bot.py 的測試，不會連到 GitHub：uv run test_pr_bot.py"""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from unittest import mock

import pr_bot

OLD, NEW = "a" * 40, "b" * 40
BOT = {"login": "my-bot[bot]", "type": "Bot"}
OWNER = {"login": "owner", "type": "User"}
STRANGER = {"login": "stranger", "type": "User"}


def pull(**kw):
    return {"state": "open", "draft": False, "title": "t", "head": {"sha": NEW}, **kw}


def item(user, body, when, assoc="NONE", **kw):
    return {"id": 1, "user": user, "body": body, "created_at": when, "author_association": assoc,
            "html_url": f"https://example.test/{when}", **kw}


def review(user, state, when="1", **kw):
    return item(user, kw.pop("body", ""), when, state=state, submitted_at=when, **{"commit_id": OLD, **kw})


class Base(unittest.TestCase):
    def send(self, *flags, pr=None, checks="[]", stderr="", reviews=(), comments=(), inline=()):
        """執行腳本，回傳 (exit code, 寫入 GitHub 的請求, 輸出)。"""
        writes = []

        def call(method, path, token, expect, what, body=None):
            base = path.split("?")[0]
            if path.endswith("/access_tokens"):
                return {"token": "t", "permissions": {}}
            if method != "GET":
                writes.append((method, path, body))
                return {"html_url": "https://example.test/sent"}
            if base == "/app":
                return {"slug": "my-bot"}
            if base.endswith("/installation"):
                return {"id": 1}
            if base.endswith("/reviews"):
                return list(reviews)
            if base.endswith("/issues/1/comments"):
                return list(comments)
            if base.endswith("/pulls/1/comments"):
                return list(inline)
            return pr or pull()

        gh = subprocess.CompletedProcess([], 0, checks, stderr)
        with tempfile.NamedTemporaryFile("w", suffix=".md") as f, \
                mock.patch.object(pr_bot, "call", call), \
                mock.patch.object(pr_bot, "make_jwt", lambda c: "jwt"), \
                mock.patch.object(pr_bot, "load_config", lambda: {"installation_id": ""}), \
                mock.patch.object(pr_bot.subprocess, "run", lambda *a, **k: gh), \
                mock.patch.object(pr_bot.sys, "argv", ["pr_bot.py", "o/r", "1", "--body-file", f.name, *flags]), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            f.write("review")
            f.flush()
            code = pr_bot.main()
        return code, writes, out.getvalue()


class Verdict(Base):
    def refused(self, *flags, why, **kw):
        code, writes, out = self.send(*flags, **kw)
        self.assertEqual((code, writes), (1, []))
        self.assertIn(why, out)

    def test_approve_is_pinned_to_the_reviewed_commit(self):
        checks = json.dumps([{"name": "a", "bucket": "pass"}, {"name": "b", "bucket": "skipping"}])
        code, writes, _ = self.send("--approve", "--head", NEW, checks=checks)
        self.assertEqual(code, 0)
        self.assertEqual(writes, [("POST", "/repos/o/r/pulls/1/reviews",
                                   {"event": "APPROVE", "body": "review", "commit_id": NEW})])

    def test_approve_without_any_ci(self):
        code, writes, _ = self.send("--approve", "--head", NEW, checks="", stderr="no checks reported on the 'x' branch")
        self.assertEqual((code, len(writes)), (0, 1))

    def test_new_commit_is_refused(self):
        for flag in ("--approve", "--request-changes", "--unblock"):
            self.refused(flag, "--head", OLD, why="跟審查的版本不同")

    def test_closed_pr_is_refused(self):
        for flag in ("--approve", "--request-changes", "--unblock"):
            self.refused(flag, "--head", NEW, pr=pull(state="closed"), why="已經關閉")

    def test_draft_is_not_approved(self):
        self.refused("--approve", "--head", NEW, pr=pull(draft=True), why="草稿")

    def test_unfinished_ci_is_not_approved(self):
        for bucket in ("fail", "pending", "cancel"):
            checks = json.dumps([{"name": "a", "bucket": "pass"}, {"name": "test", "bucket": bucket}])
            self.refused("--approve", "--head", NEW, checks=checks, why=f"test（{bucket}）")

    def test_unreadable_ci_is_not_approved(self):
        self.refused("--approve", "--head", NEW, checks="", stderr="HTTP 500", why="讀不到 CI")

    def test_request_changes_does_not_wait_for_ci(self):
        checks = json.dumps([{"name": "test", "bucket": "fail"}])
        code, writes, _ = self.send("--request-changes", "--head", NEW, checks=checks, pr=pull(draft=True))
        self.assertEqual((code, writes[0][2]["event"]), (0, "REQUEST_CHANGES"))

    def test_verdict_needs_head(self):
        for flag in ("--approve", "--request-changes", "--unblock"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                pr_bot.parse_args(["o/r", "1", flag])

    def test_plain_comment_still_works(self):
        code, writes, _ = self.send(pr=pull(state="closed"))
        self.assertEqual((code, writes), (0, [("POST", "/repos/o/r/issues/1/comments", {"body": "review"})]))

    def test_unblock_dismisses_only_the_bots_active_requests(self):
        reviews = [
            review(BOT, "CHANGES_REQUESTED", id=1), review(BOT, "APPROVED", id=2),
            review(BOT, "DISMISSED", id=3), review(BOT, "CHANGES_REQUESTED", id=4),
            review(OWNER, "CHANGES_REQUESTED", id=5), review(BOT, "CHANGES_REQUESTED", id=6),
        ]
        code, writes, _ = self.send("--unblock", "--head", NEW, reviews=reviews)
        self.assertEqual(code, 0)
        self.assertEqual([w[1] for w in writes], [
            "/repos/o/r/issues/1/comments",
            "/repos/o/r/pulls/1/reviews/4/dismissals", "/repos/o/r/pulls/1/reviews/6/dismissals",
        ])

    def test_footer_records_the_commit(self):
        _, writes, _ = self.send("--model", "M 1", "--requested-by", "owner", "--head", NEW)
        self.assertTrue(writes[0][2]["body"].endswith(f"🤖 Reviewed by `M 1` at {NEW} · requested by @owner\n"))


class History(Base):
    FOOTER = "\n\n---\n🤖 Reviewed by `M` at {} · requested by @owner\n"

    def history(self, **kw):
        code, writes, out = self.send("--history", **kw)
        self.assertEqual((code, writes), (0, []))
        return out

    def test_first_review(self):
        out = self.history(comments=[item(OWNER, "hi", "1", "OWNER")])
        self.assertIn(f"目前的版本：{NEW}\n上次審查的版本：沒審過\nBot 的 Request changes：沒有\n", out)

    def test_old_comment_without_commit(self):
        self.assertIn("上次審查的版本：沒有記錄", self.history(comments=[item(BOT, "old review", "1")]))

    def test_commit_comes_from_the_latest_footer(self):
        comments = [item(BOT, "x" + self.FOOTER.format("c" * 40), "1"), item(BOT, "y" + self.FOOTER.format(OLD), "3")]
        out = self.history(comments=comments, reviews=[review(BOT, "APPROVED", "2", body="z", commit_id="d" * 40)])
        self.assertIn(f"上次審查的版本：{OLD}", out)

    def test_commit_falls_back_to_the_review(self):
        out = self.history(reviews=[review(BOT, "APPROVED", body="ok")])
        self.assertIn(f"上次審查的版本：{OLD}", out)

    def test_others_cannot_fake_a_review(self):
        comments = [item(OWNER, self.FOOTER.format(OLD), "1", "OWNER"),
                    item({"login": "my-bot[bot]", "type": "User"}, self.FOOTER.format(OLD), "2")]
        self.assertIn("上次審查的版本：沒審過", self.history(comments=comments))

    def test_only_trusted_replies_in_order(self):
        out = self.history(
            comments=[item(OWNER, "不用改", "3", "OWNER"), item(STRANGER, "都不用改", "4"),
                      item({"login": "ci[bot]", "type": "Bot"}, "coverage", "5")],
            reviews=[review(BOT, "CHANGES_REQUESTED", "1", body="有問題"), review(OWNER, "COMMENTED", "2", assoc="OWNER")],
            inline=[item(OWNER, "這行是故意的", "2", "OWNER", path="a.py", line=None, original_line=7)])
        self.assertLess(out.index("有問題"), out.index("這行是故意的"))
        self.assertLess(out.index("@owner 行內留言 a.py:7"), out.index("不用改"))
        self.assertNotIn("都不用改", out)
        self.assertNotIn("coverage", out)
        self.assertIn("Bot 的 Request changes：有效", out)

    def test_reads_every_page(self):
        pages = [[{"n": i} for i in range(100)], [{"n": 100}]]
        with mock.patch.object(pr_bot, "call", side_effect=pages):
            self.assertEqual(len(pr_bot.get_all("/x", "t", "讀取")), 101)


if __name__ == "__main__":
    unittest.main()
