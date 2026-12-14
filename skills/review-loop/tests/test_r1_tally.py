import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TALLY = Path(__file__).parents[1] / "scripts" / "r1_tally.py"


def load_tally_module():
    """r1_tally.py をモジュールとして読み込む (gh を差し替えるテスト用)。"""
    spec = importlib.util.spec_from_file_location("r1_tally_under_test", TALLY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def record(ts, codex="ok", claude="ok", findings=(), repo="sample", log_path="/tmp/review-loop/log.md"):
    """r1-sources.jsonl の 1 行分の記録を作る。"""
    return {
        "ts": ts,
        "repo": repo,
        "log_path": log_path,
        "codex": codex,
        "claude": claude,
        "findings": [
            {"source": source, "class": klass, "file": "a.py", "summary": "s"}
            for source, klass in findings
        ],
    }


class R1TallyTest(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.jsonl = self.root / "r1-sources.jsonl"

    def tearDown(self):
        self.tempdir.cleanup()

    def _write(self, *lines):
        """記録 (dict) か生の文字列を 1 行ずつ JSONL に書く。"""
        with self.jsonl.open("w") as file:
            for line in lines:
                file.write((line if isinstance(line, str) else json.dumps(line)) + "\n")

    def _tally(self, *args):
        """r1_tally.py を起動し、結果を返す。"""
        return subprocess.run(
            [sys.executable, str(TALLY), "--file", str(self.jsonl), *args],
            capture_output=True,
            text=True,
        )

    def test_counts_claude_only_blockers(self):
        """Claude だけが見つけたブロッカーの件数を主な結果として出す。"""
        self._write(
            record("2026-12-07T10:00:00+09:00", findings=[
                ("claude", "blocker"), ("claude", "blocker"), ("both", "blocker"),
                ("codex", "blocker"), ("claude", "follow_up"), ("claude", "dismissed"),
            ]),
            record("2026-12-08T10:00:00Z", codex="failed", findings=[
                ("claude", "blocker"),
            ]),
        )

        result = self._tally()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Claude だけが見つけたブロッカー: 3 件", result.stdout)
        self.assertIn("R1 の回数: 2", result.stdout)

    def test_json_output_has_breakdowns(self):
        """--json では回数・各体の状態・見つけた側 × 分類の件数を JSON で出す。"""
        self._write(
            record("2026-12-07T10:00:00+09:00", claude="skipped", findings=[
                ("codex", "blocker"), ("codex", "suggestion"),
            ]),
            record("2026-12-08T10:00:00+09:00", codex="failed", findings=[
                ("claude", "blocker"), ("both", "follow_up"),
            ]),
        )

        result = self._tally("--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["rounds"], 2)
        self.assertEqual(data["status"]["codex"], {"ok": 1, "failed": 1, "skipped": 0})
        self.assertEqual(data["status"]["claude"], {"ok": 1, "failed": 0, "skipped": 1})
        self.assertEqual(data["findings"]["codex"]["blocker"], 1)
        self.assertEqual(data["findings"]["codex"]["suggestion"], 1)
        self.assertEqual(data["findings"]["both"]["follow_up"], 1)
        self.assertEqual(data["claude_only_blockers"], 1)
        self.assertEqual(data["broken_lines"], 0)

    def test_filters_by_since_and_until(self):
        """--since・--until はその日を含めて期間を絞る。"""
        self._write(
            record("2026-12-05T23:59:00+09:00", findings=[("claude", "blocker")]),
            record("2026-12-06T00:00:00+09:00", findings=[("claude", "blocker")]),
            record("2026-12-20T23:00:00+09:00", findings=[("claude", "blocker")]),
            record("2026-12-21T00:00:00+09:00", findings=[("claude", "blocker")]),
        )

        result = self._tally("--since", "2026-12-06", "--until", "2026-12-20", "--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["rounds"], 2)
        self.assertEqual(data["claude_only_blockers"], 2)

    def test_skips_broken_lines_with_warning(self):
        """壊れた行は数えず、件数を警告として出す。"""
        self._write(
            "{not json",
            "[1, 2]",
            json.dumps(record("not-a-date")),
            json.dumps(record("2026-12-07T10:00:00+09:00", codex="maybe")),
            json.dumps(record("2026-12-07T10:00:00+09:00",
                              findings=[("someone", "blocker")])),
            "",
            record("2026-12-07T10:00:00+09:00", findings=[("claude", "blocker")]),
        )

        result = self._tally("--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["rounds"], 1)
        self.assertEqual(data["broken_lines"], 5)
        self.assertIn("5", result.stderr)
        self.assertIn("壊れた行", result.stderr)

    def test_missing_file_counts_zero(self):
        """ファイルが無ければ 0 件として正常終了する。"""
        result = self._tally("--since", "2026-12-06")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("R1 の回数: 0", result.stdout)
        self.assertIn("Claude だけが見つけたブロッカー: 0 件", result.stdout)

    def test_rejects_invalid_date_option(self):
        """--since の形が YYYY-MM-DD でなければ使い方の誤りとして断る。"""
        result = self._tally("--since", "12/06")

        self.assertEqual(result.returncode, 2)


TS = "2026-12-07T10:00:00+09:00"


class R1TallyDecisionTest(unittest.TestCase):
    """足した集計 (リポジトリ別・除く先・手間・判定・本物の判定・見逃し) のテスト。"""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.jsonl = self.root / "r1-sources.jsonl"
        self.module = load_tally_module()
        self.gh_calls = []

    def tearDown(self):
        self.tempdir.cleanup()

    def _write(self, *records):
        """記録を 1 行ずつ JSONL に書く。"""
        with self.jsonl.open("w") as file:
            for item in records:
                file.write(json.dumps(item) + "\n")

    def _log(self, name, first_line):
        """1 行目だけのログを作り、そのパスを返す。"""
        path = self.root / name
        path.write_text(first_line + "\n本文\n", encoding="utf-8")
        return str(path)

    def _main(self, *args):
        """モジュールの main をそのまま呼び、(終了コード, stdout, stderr) を返す。"""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.module.main(["--file", str(self.jsonl), *args])
            except SystemExit as error:
                code = error.code
        return code, out.getvalue(), err.getvalue()

    def _json(self, *args):
        """--json で main を呼び、読んだ JSON を返す。"""
        code, out, err = self._main("--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def _fake_gh(self, prs_by_branch, reverts=(), fail_branches=()):
        """run_gh を差し替える。ブランチごとの PR の一覧と、取り消しの PR の一覧を返す。"""
        def fake(args):
            self.gh_calls.append(list(args))
            if "--head" in args:
                branch = args[args.index("--head") + 1]
                if branch in fail_branches:
                    raise self.module.GhError("network down")
                return prs_by_branch.get(branch, [])
            return list(reverts)
        self.module.run_gh = fake

    def _rounds(self, repo, n, blockers=0, claude="ok"):
        """repo の R1 を n 回分作る。先頭の blockers 回に Claude だけのブロッカーを 1 件ずつ入れる。"""
        return [
            record(TS, claude=claude, repo=repo,
                   findings=[("claude", "blocker")] if i < blockers else [("codex", "suggestion")])
            for i in range(n)
        ]

    def _branch_records(self, branches, total_rounds):
        """ブランチごとに Claude だけのブロッカー 1 件の記録を作り、残りはブロッカー無しで total_rounds 回にする。"""
        records = []
        for branch in branches:
            log = self._log(f"{branch.replace('/', '_')}.md", f"# review-loop: beta / {branch} (基準 origin/main)")
            records.append(record(TS, repo="beta", log_path=log, findings=[("claude", "blocker")]))
        records.extend(self._rounds("beta", total_rounds - len(branches)))
        return records

    def test_by_repo_breakdown(self):
        """リポジトリ別に R1 回数・Claude だけの分類・ブロッカーの見つけた側を数える。"""
        self._write(
            record(TS, repo="alpha", findings=[("claude", "blocker"), ("claude", "dismissed"), ("both", "blocker")]),
            record(TS, repo="alpha", findings=[("codex", "blocker")]),
            record(TS, repo="beta", findings=[("claude", "suggestion")]),
        )

        data = self._json()

        alpha = data["by_repo"]["alpha"]
        self.assertEqual(alpha["rounds"], 2)
        self.assertEqual(alpha["claude_only"], {"blocker": 1, "follow_up": 0, "suggestion": 0, "dismissed": 1})
        self.assertEqual(alpha["blockers"], {"both": 1, "codex": 1, "claude": 1})
        self.assertEqual(data["by_repo"]["beta"]["rounds"], 1)
        # 既存のキーは今までどおり残る。
        self.assertEqual(data["claude_only_blockers"], 1)

    def test_default_exclude_is_a_craft(self):
        """既定では a-craft を除いた数を kept に出し、全部の数も出す。"""
        self._write(*self._rounds("a-craft", 3, blockers=3), *self._rounds("beta", 2, blockers=1))

        data = self._json()

        self.assertEqual(data["excluded_repos"], ["a-craft"])
        self.assertEqual(data["kept"]["rounds"], 2)
        self.assertEqual(data["kept"]["claude_only_blockers"], 1)
        self.assertAlmostEqual(data["kept"]["blockers_per_100"], 50.0)
        self.assertEqual(data["all"]["rounds"], 5)
        self.assertAlmostEqual(data["all"]["blockers_per_100"], 80.0)

    def test_exclude_repo_replaces_default(self):
        """--exclude-repo を渡すと既定 (a-craft) を置き換える。繰り返しも受ける。"""
        self._write(*self._rounds("a-craft", 1), *self._rounds("beta", 1), *self._rounds("gamma", 2))

        data = self._json("--exclude-repo", "beta", "--exclude-repo", "gamma")

        self.assertEqual(data["excluded_repos"], ["beta", "gamma"])
        self.assertEqual(data["kept"]["rounds"], 1)

    def test_effort_counts(self):
        """手間: Claude だけの指摘の総数・1 回あたり・dismissed の割合・ブロッカー 1 件あたり。"""
        self._write(
            record(TS, repo="beta", findings=[
                ("claude", "blocker"), ("claude", "follow_up"), ("claude", "suggestion"), ("claude", "dismissed"),
                ("codex", "blocker"),
            ]),
            record(TS, repo="beta", findings=[("claude", "dismissed")]),
            record(TS, repo="a-craft", findings=[("claude", "suggestion")]),
        )

        data = self._json()

        kept = data["effort"]["kept"]
        self.assertEqual(kept["claude_only_checked"], 5)
        self.assertAlmostEqual(kept["per_round"], 2.5)
        self.assertEqual(kept["dismissed"], 2)
        self.assertAlmostEqual(kept["dismissed_ratio"], 0.4)
        self.assertAlmostEqual(kept["per_blocker"], 5.0)
        self.assertEqual(data["effort"]["all"]["claude_only_checked"], 6)

    def test_effort_per_blocker_dash_without_blockers(self):
        """ブロッカーが 0 件なら、ブロッカー 1 件あたりは「-」で出す。"""
        self._write(record(TS, repo="beta", findings=[("claude", "suggestion")]))

        code, out, err = self._main()

        self.assertEqual(code, 0, err)
        self.assertIn("ブロッカー 1 件あたり - 件", out)
        self.assertIsNone(self._json()["effort"]["kept"]["per_blocker"])

    def test_decision_stop_without_check_prs(self):
        """--check-prs なしでも、全部を上限とした率が線未満なら「やめる」。最後の行が判定。"""
        self._write(*self._rounds("beta", 100, blockers=1))

        code, out, err = self._main()

        self.assertEqual(code, 0, err)
        lines = out.strip().splitlines()
        self.assertEqual(lines[-1], "判定: やめる")
        self.assertEqual(lines[-2], "Claude だけが見つけたブロッカー: 1 件")

    def test_decision_undecided_without_check_prs(self):
        """--check-prs なしで上限が線以上なら「決められない（--check-prs で本物を数える）」。"""
        self._write(*self._rounds("beta", 10, blockers=1))

        code, out, err = self._main()

        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip().splitlines()[-1], "判定: 決められない（--check-prs で本物を数える）")

    def test_stop_below_option(self):
        """--stop-below で線を変えられる。"""
        self._write(*self._rounds("beta", 10, blockers=1))

        data = self._json("--stop-below", "20")

        self.assertEqual(data["decision"], "判定: やめる")

    def test_decision_undecided_when_no_rounds(self):
        """除く先を除いた R1 が 0 回なら「決められない（R1 が 0 回）」。"""
        self._write(*self._rounds("a-craft", 5, blockers=0))

        data = self._json()

        self.assertEqual(data["decision"], "判定: 決められない（R1 が 0 回）")

    def test_decision_undecided_when_claude_never_ran(self):
        """Claude が ok だった R1 が 0 回なら「決められない（Claude が一度も動いていない）」。"""
        self._write(*self._rounds("beta", 5, claude="skipped"))

        data = self._json()

        self.assertEqual(data["decision"], "判定: 決められない（Claude が一度も動いていない）")

    def test_per_100_denominator_is_claude_ok_rounds(self):
        """skipped・failed の R1 は 100 回あたりの分母に入れない (ok 2 回 + skipped 2 回 + ブロッカー 1 件 → 50.0)。"""
        self._write(*self._rounds("beta", 2, blockers=1), *self._rounds("beta", 2, claude="skipped"))

        data = self._json()

        self.assertEqual(data["kept"]["rounds"], 4)
        self.assertEqual(data["kept"]["claude_ok_rounds"], 2)
        self.assertAlmostEqual(data["kept"]["blockers_per_100"], 50.0)
        self.assertAlmostEqual(data["decision_rates"]["upper"], 50.0)

    def test_failed_rounds_not_in_denominator(self):
        """failed の R1 も分母に入れない (ok 1 回 + failed 3 回 + ブロッカー 1 件 → 100.0)。"""
        self._write(*self._rounds("beta", 1, blockers=1), *self._rounds("beta", 3, claude="failed"))

        data = self._json()

        self.assertEqual(data["all"]["claude_ok_rounds"], 1)
        self.assertAlmostEqual(data["all"]["blockers_per_100"], 100.0)

    def test_decision_upper_divides_by_claude_ok(self):
        """--check-prs なしの上限は ok の回で割る。全 R1 で割れば線未満でも、ok の回で割って線以上なら やめない。"""
        # 全 100 回で割れば 1.0 (線 2.0 未満) だが、ok 40 回で割ると 2.5 (線以上)。
        self._write(*self._rounds("beta", 40, blockers=1), *self._rounds("beta", 60, claude="skipped"))

        data = self._json()

        self.assertAlmostEqual(data["decision_rates"]["upper"], 2.5)
        self.assertEqual(data["decision"], "判定: 決められない（--check-prs で本物を数える）")

    def test_check_prs_rates_divide_by_claude_ok(self):
        """--check-prs ありの本物だけ・不明も数える率も ok の回で割る。"""
        # ブロッカー 2 件 (本物 1・不明 1) + ok 8 回 + skipped 10 回 → ok は 10 回。
        self._write(*self._branch_records(["kozasa/fix-a", "kozasa/fix-b"], 10),
                    *self._rounds("beta", 10, claude="skipped"))
        self._fake_gh({
            "kozasa/fix-a": [{"number": 5, "state": "MERGED", "mergedAt": "2026-12-08T00:00:00Z",
                              "url": "u5", "mergeCommit": {"oid": "abcdef1234567"}}],
        })

        data = self._json("--check-prs", "--gh-owner", "owner")

        self.assertAlmostEqual(data["decision_rates"]["real"], 10.0)
        self.assertAlmostEqual(data["decision_rates"]["real_with_unknown"], 20.0)

    def test_by_repo_and_effort_use_claude_ok_rounds(self):
        """リポジトリ別に Claude ok の回数を出し、手間の 1 回あたりも ok の回で割る。"""
        self._write(
            record(TS, repo="beta", findings=[("claude", "suggestion"), ("claude", "dismissed")]),
            record(TS, repo="beta", claude="skipped", findings=[("codex", "blocker")]),
            record(TS, repo="beta", claude="failed"),
            record(TS, repo="gamma", claude="skipped"),
        )

        data = self._json()

        self.assertEqual(data["by_repo"]["beta"]["rounds"], 3)
        self.assertEqual(data["by_repo"]["beta"]["claude_ok_rounds"], 1)
        self.assertEqual(data["by_repo"]["gamma"]["claude_ok_rounds"], 0)
        self.assertAlmostEqual(data["effort"]["kept"]["per_round"], 2.0)

    def test_effort_per_round_none_without_claude_ok(self):
        """Claude が ok の回が 0 なら手間の 1 回あたりは None。"""
        self._write(*self._rounds("beta", 3, claude="skipped"))

        self.assertIsNone(self._json()["effort"]["kept"]["per_round"])

    def test_text_shows_claude_ok_denominator(self):
        """文の出力で、分母が Claude ok の回だと分かる行を出す。"""
        self._write(*self._rounds("beta", 2, blockers=1), *self._rounds("beta", 2, claude="skipped"))

        code, out, err = self._main()

        self.assertEqual(code, 0, err)
        self.assertIn("全部: R1 4 回（Claude ok 2 回） / Claude だけのブロッカー 1 件"
                      " / Claude ok の R1 100 回あたり 50.0 件", out)
        self.assertIn("除く先 (a-craft) を除く: R1 4 回（Claude ok 2 回）", out)
        self.assertIn("  beta: R1=4 / Claude ok=2 / ", out)
        self.assertIn("線 2.0 件/Claude ok の R1 100 回 と比べる率: 上限 (本物の判定前) 50.0", out)
        self.assertIn("Claude ok の R1 1 回あたり 0.5 件", out)

    def test_check_prs_requires_owner(self):
        """--check-prs に --gh-owner が無ければ使い方の誤り (終了コード 2)。"""
        self._write(*self._rounds("beta", 1))

        code, out, err = self._main("--check-prs")

        self.assertEqual(code, 2)
        self.assertIn("--gh-owner", err)

    def test_check_prs_real_continue(self):
        """マージ済みで取り消し無しは本物。両方の率が線以上なら「続ける」。"""
        self._write(*self._branch_records(["kozasa/fix-a", "kozasa/fix-b"], 10))
        self._fake_gh({
            "kozasa/fix-a": [{"number": 5, "state": "MERGED", "mergedAt": "2026-12-08T00:00:00Z",
                              "url": "https://example.test/pr/5", "mergeCommit": {"oid": "abcdef1234567"}}],
            "kozasa/fix-b": [{"number": 6, "state": "MERGED", "mergedAt": "2026-12-08T00:00:00Z",
                              "url": "https://example.test/pr/6", "mergeCommit": {"oid": "1111111222"}}],
        })

        data = self._json("--check-prs", "--gh-owner", "owner")

        rows = data["pr_checks"]["rows"]
        self.assertEqual([row["verdict"] for row in rows], ["本物", "本物"])
        self.assertEqual(rows[0]["branch"], "kozasa/fix-a")
        self.assertEqual(rows[0]["url"], "https://example.test/pr/5")
        self.assertEqual(data["pr_checks"]["kept"], {"本物": 2, "本物でない": 0, "不明": 0})
        self.assertEqual(data["decision"], "判定: 続ける")
        head_call = next(call for call in self.gh_calls if "--head" in call)
        self.assertEqual(head_call[:4], ["pr", "list", "--repo", "owner/beta"])

    def test_check_prs_closed_and_reverted_are_not_real(self):
        """閉じたままの PR と、マージ後に取り消された PR は本物でない。全部本物でなければ「やめる」。"""
        self._write(*self._branch_records(["kozasa/closed", "kozasa/reverted", "kozasa/sha-reverted"], 10))
        self._fake_gh({
            "kozasa/closed": [{"number": 7, "state": "CLOSED", "mergedAt": None, "url": "u7", "mergeCommit": None}],
            "kozasa/reverted": [{"number": 8, "state": "MERGED", "mergedAt": "2026-12-08T00:00:00Z",
                                 "url": "u8", "mergeCommit": {"oid": "8888888aaaa"}}],
            "kozasa/sha-reverted": [{"number": 9, "state": "MERGED", "mergedAt": "2026-12-08T00:00:00Z",
                                     "url": "u9", "mergeCommit": {"oid": "9999999BBBB"}}],
        }, reverts=[
            # 対象より前のマージは取り消しに数えない。#80 は #8 と別の番号。
            {"number": 20, "title": "Revert #8", "body": "", "mergedAt": "2026-12-07T00:00:00Z"},
            {"number": 21, "title": "Revert fix (#80)", "body": "", "mergedAt": "2026-12-09T00:00:00Z"},
            {"number": 22, "title": "Revert \"fix\"", "body": "Reverts #8", "mergedAt": "2026-12-09T00:00:00Z"},
            {"number": 23, "title": "Revert other", "body": "This reverts commit 9999999bbbb.",
             "mergedAt": "2026-12-09T00:00:00Z"},
        ])

        data = self._json("--check-prs", "--gh-owner", "owner")

        rows = {row["branch"]: row for row in data["pr_checks"]["rows"]}
        self.assertEqual(rows["kozasa/closed"]["verdict"], "本物でない")
        self.assertEqual(rows["kozasa/reverted"]["verdict"], "本物でない")
        self.assertIn("#22", rows["kozasa/reverted"]["reason"])
        self.assertEqual(rows["kozasa/sha-reverted"]["verdict"], "本物でない")
        self.assertEqual(data["decision"], "判定: やめる")
        # 取り消しの検索は repo ごとに 1 回だけ。
        self.assertEqual(sum(1 for call in self.gh_calls if "--head" not in call), 1)

    def test_check_prs_unknown_cases_split_decision(self):
        """ログ無し・ブランチ読めない・PR 無し・gh 失敗は不明。率が分かれたら「決められない（不明 N 件を人が見る）」。"""
        missing = record(TS, repo="beta", log_path=str(self.root / "nothing.md"), findings=[("claude", "blocker")])
        unreadable = record(TS, repo="beta", log_path=self._log("bad.md", "# review-loop: other-repo 何か"),
                            findings=[("claude", "blocker")])
        no_pr = record(TS, repo="beta", log_path=self._log("nopr.md", "# review-loop ログ: beta kozasa/no-pr"),
                       findings=[("claude", "blocker")])
        failing = record(TS, repo="beta", log_path=self._log("fail.md", "# review-loop: beta feature/fail-x"),
                         findings=[("claude", "blocker")])
        self._write(missing, unreadable, no_pr, failing, *self._rounds("beta", 296))
        self._fake_gh({}, fail_branches={"feature/fail-x"})

        # 300 回で本物 0 件 (0.0) と、不明も数えた 4 件 (1.3) の間に線 1.0 を置いて分ける。
        data = self._json("--check-prs", "--gh-owner", "owner", "--stop-below", "1.0")

        rows = data["pr_checks"]["rows"]
        self.assertEqual([row["verdict"] for row in rows], ["不明"] * 4)
        self.assertEqual(rows[0]["reason"], "ログが無い")
        self.assertEqual(rows[1]["reason"], "ブランチが読めない")
        self.assertEqual(rows[2]["reason"], "PR が見つからない")
        self.assertIn("gh が失敗", rows[3]["reason"])
        self.assertEqual(rows[3]["branch"], "feature/fail-x")
        self.assertEqual(data["decision"], "判定: 決められない（不明 4 件を人が見る）")

    def test_check_prs_calls_gh_once_per_branch(self):
        """同じログ・同じブランチの記録が何件あっても、PR の検索はブランチごとに 1 回。"""
        log = self._log("same.md", "# review-loop: beta kozasa/same")
        self._write(
            record(TS, repo="beta", log_path=log, findings=[("claude", "blocker"), ("claude", "blocker")]),
            record(TS, repo="beta", log_path=log, findings=[("claude", "blocker")]),
        )
        self._fake_gh({"kozasa/same": []})

        data = self._json("--check-prs", "--gh-owner", "owner")

        self.assertEqual(len(data["pr_checks"]["rows"]), 3)
        self.assertEqual(sum(1 for call in self.gh_calls if "--head" in call), 1)

    def test_check_prs_text_lists_blockers(self):
        """文の出力にブロッカーの一覧と件数が出る。"""
        self._write(*self._branch_records(["kozasa/fix-a"], 2))
        self._fake_gh({"kozasa/fix-a": []})

        code, out, err = self._main("--check-prs", "--gh-owner", "owner")

        self.assertEqual(code, 0, err)
        self.assertIn("beta / kozasa/fix-a / - / 不明 / PR が見つからない", out)
        self.assertIn("件数 (除く先を除く): 本物=0 本物でない=0 不明=1", out)

    def test_no_gh_without_check_prs(self):
        """--check-prs なしでは gh を呼ばない。"""
        self._write(*self._branch_records(["kozasa/fix-a"], 2))
        self._fake_gh({})

        data = self._json("--gh-owner", "owner")

        self.assertEqual(self.gh_calls, [])
        self.assertIsNone(data["pr_checks"])

    def test_misses_filters_weeks_by_period(self):
        """--misses は期間に重なる週 (月曜〜日曜) の行だけ出す。"""
        self._write(*self._rounds("beta", 1))
        misses = self.root / "misses.json"
        row = {"shape": "Codex だけ", "total": 1, "merged": 10, "rate": "10.0%"}
        misses.write_text(json.dumps({"rows": [
            {**row, "week": "2026-11-23"},
            {**row, "week": "2026-11-30"},
            {**row, "week": "2026-12-14", "shape": "Codex＋Claude"},
            {**row, "week": "2026-12-21"},
        ]}), encoding="utf-8")
        period = ("--since", "2026-12-06", "--until", "2026-12-20", "--misses", str(misses))

        data = self._json(*period)
        code, out, err = self._main(*period)

        self.assertEqual([row["week"] for row in data["misses"]], ["2026-11-30", "2026-12-14"])
        self.assertIn("Codex＋Claude 2026-12-14: total=1 merged=10 rate=10.0%", out)

    def test_misses_broken_file_warns_and_skips(self):
        """misses.json が無い・形が違うときは警告を出して節を飛ばし、終了コードは 0。"""
        self._write(*self._rounds("beta", 1))
        broken = self.root / "broken.json"
        broken.write_text(json.dumps({"rows": [{"week": "not-a-date", "shape": "x"}]}), encoding="utf-8")

        for path in (broken, self.root / "missing.json"):
            code, out, err = self._main("--misses", str(path))
            self.assertEqual(code, 0)
            self.assertIn("misses.json", err)
            self.assertNotIn("Orchestrator の見逃し", out)
        self.assertIsNone(self._json("--misses", str(broken))["misses"])


if __name__ == "__main__":
    unittest.main()
