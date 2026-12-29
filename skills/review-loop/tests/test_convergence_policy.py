from pathlib import Path
import unittest


SKILL = Path(__file__).parents[1] / "SKILL.md"


class ConvergencePolicyTests(unittest.TestCase):
    def setUp(self):
        self.text = SKILL.read_text()

    def test_round_two_and_later_use_focused_review(self):
        """初回は全体、修正後は修正差分と影響範囲を確認する。"""
        self.assertIn("R1は変更全体", self.text)
        self.assertIn("R2以降は修正差分と影響範囲", self.text)
        self.assertIn("--focus-path", self.text)

    def test_claude_code_passes_focus_paths_to_code_review(self):
        """Claude Code では R1 は対象なし、R2以降は記録した対象パスを code-review に渡す。"""
        self.assertIn("R1は対象なしで起動する", self.text)
        self.assertIn("記録した対象パス（準備の手順4の欄）を `code-review` の対象として並べて渡す", self.text)
        self.assertIn("/code-review medium <path1> <path2>", self.text)
        self.assertIn("CHANGELOG.md#21329", self.text)

    def test_claude_code_r1_checks_upstream_before_no_target(self):
        """upstream が基準ブランチでなければ、R1 も親が固定した差分を渡す。"""
        self.assertIn("git rev-parse --abbrev-ref @{upstream}", self.text)
        self.assertIn("Phase 0）の引用", self.text)

    def test_claude_code_r1_requires_default_branch_and_explicit_base(self):
        """既定ブランチも基準ブランチと一致するときだけ対象なし。違えば親が差分ファイルで比べる相手を固定する。"""
        self.assertIn("git rev-parse --abbrev-ref origin/HEAD", self.text)
        self.assertIn("両方が基準ブランチ（`origin/main` 等）と一致するときだけ", self.text)
        self.assertIn("比べる相手を `code-review` に任せず親の側で固定する", self.text)
        self.assertIn("git diff <基準ブランチ>...HEAD", self.text)
        self.assertIn("その差分ファイルを対象として渡す", self.text)

    def test_r1_adds_claude_second_reviewer_on_same_packet(self):
        """R1 は束を 1 つ書き出し、同じ束を Codex と Claude のサブエージェントに渡す。"""
        self.assertIn("R1 の 2 体目", self.text)
        self.assertIn("--write-packet", self.text)
        self.assertIn("--packet", self.text)
        self.assertIn("--check-result", self.text)
        self.assertIn("subagent_type は `general-purpose`", self.text)
        self.assertIn("Codex の結果は見せない", self.text)
        self.assertIn("「両方 / Codex だけ / Claude だけ」", self.text)
        self.assertIn("片方だけの指摘は、親がコードを読んで確かめてから分類する", self.text)

    def test_r1_handles_one_reviewer_failing(self):
        """R1 は片方が失敗しても残りの 1 体で続け、両方失敗のときだけ打ち切る。"""
        self.assertIn("Claude の指摘だけで R1 を続ける", self.text)
        self.assertIn("Codex 1 体で続ける", self.text)
        self.assertIn("両方とも失敗したときだけ", self.text)
        self.assertIn("R1 で Codex が失敗したときは", self.text)

    def test_r1_records_sources_to_jsonl_for_trial(self):
        """R1 ごとに JSONL へ 1 行足し、r1_tally.py で試しの期間を数える。"""
        self.assertIn("~/.review-loop/r1-sources.jsonl", self.text)
        self.assertIn("R1 の 2 体の突き合わせ", self.text)
        self.assertIn("r1_tally.py", self.text)
        self.assertIn("2026-12-20", self.text)
        # やめる線: 本物の Claude だけのブロッカーが a-craft を除いた 100 回あたり 2 件未満 (2026-12-10 の赤ペン)。
        self.assertIn("--check-prs --gh-owner", self.text)
        self.assertIn("a-craft を除いた R1 100 回あたり 2 件未満", self.text)
        self.assertIn("判定: 決められない", self.text)
        for key in ('"source"', '"class"', '"codex"', '"claude"', '"findings"'):
            self.assertIn(key, self.text)

    def test_findings_have_three_actionable_levels(self):
        """指摘分類ごとの処置が明記されている。"""
        self.assertIn("ブロッカー", self.text)
        self.assertIn("フォローアップ", self.text)
        self.assertIn("提案", self.text)
        self.assertNotIn("**high**", self.text)
        self.assertNotIn("**low**", self.text)

    def test_follow_ups_become_beads_and_conditional_merge(self):
        """ブロッカーがなく自動確認成功なら残課題を追跡して条件付き終了できる。"""
        self.assertIn("フォローアップごとに Beads", self.text)
        self.assertIn("フォローアップだけが残る", self.text)
        self.assertIn("条件付きマージ", self.text)

    def test_follow_ups_only_for_three_kinds_and_minor_defects_are_suggestions(self):
        """フォローアップは 3 つに当たるものだけ。当たらない欠陥は気になった程度として提案に入れ、課題にしない。"""
        for kind in ("利用者・受け手に見える誤り", "データ・記録の誤りや消失",
                     "安全（権限・外部送信・お金・削除）"):
            self.assertIn(kind, self.text)
        self.assertIn("`[気になった程度]`", self.text)
        self.assertIn("書く時点で分ける", self.text)
        self.assertIn("に当たらなければ親が提案（気になった程度）に分類する", self.text)
        self.assertIn("気になった程度は課題を作らず", self.text)
        self.assertIn("気になった程度も提案と同じく判定を下げない", self.text)
        self.assertIn("- [気になった程度] <指摘>（課題にしない理由: 3 つのどれにも当たらない）", self.text)
        self.assertNotIn("影響が限定され、今回の変更を危険にせず", self.text)


    def test_r1_timeout_scales_with_packet_and_is_recorded(self):
        """R1 の打ち切りは束の字数で延び、Codex を走らせるたびに所要秒数を記録する。"""
        self.assertIn("R1 は 600 秒＋束の千字ごとに 6 秒（上限 1800 秒）", self.text)
        self.assertIn("R2 以降は 600 秒", self.text)
        self.assertIn("明示した `--timeout` が優先", self.text)
        self.assertIn("~/.review-loop/codex-timing.jsonl", self.text)
        self.assertIn("REVIEW_LOOP_TIMING_LOG", self.text)
        for key in ("packet_chars", "timeout_seconds", "timeout_source", "elapsed_seconds",
                    "outcome"):
            self.assertIn(key, self.text)
        self.assertIn("R1 の Codex は Bash のバックグラウンドで走らせる", self.text)
        self.assertIn("codex-timing.jsonl で式（6 秒・1800 秒）を見直す", self.text)

    def test_hard_cases_use_astra_xhigh_and_fall_back_to_sol(self):
        """危ない件は R1 の前に 1 回だけ判定し、Astra xhigh で回し、断られたら Sol high に回し直す。"""
        for criterion in ("お金の計算", "認証や権限", "セキュリティ", "本番 DB の変更やデータ移行",
                          "原因の分からない不具合の修正", "前に失敗・やり直しになった件の作り直し"):
            self.assertIn(criterion, self.text)
        self.assertIn("迷ったら危ない件にしない", self.text)
        self.assertIn("判定はループの途中で変えない", self.text)
        self.assertIn("危ない件: なし → gpt-6.2-sol / high", self.text)
        self.assertIn('`--model gpt-6.3-astra --effort xhigh --hard-reason "<当てた目安>"`', self.text)
        self.assertIn("Astra → Sol high に回し直し", self.text)
        self.assertIn("`--hard-reason` は残す", self.text)
        self.assertIn("`hard_reason`", self.text)
        self.assertIn("使ったモデル:", self.text)
        self.assertIn("2026-12-26", self.text)


    def test_blockers_get_one_line_type_in_log(self):
        """分類のとき、ブロッカーごとに「どの仕組みの、どんな穴か」の型を 1 行でログに書く。"""
        self.assertIn("ブロッカーごとに「型」を 1 行", self.text)
        self.assertIn("どの仕組みの、どんな穴か", self.text)
        self.assertIn("同じ文言を使う", self.text)

    def test_same_type_blocker_from_r3_stops_as_design_review(self):
        """R3 以降に前のラウンドと同じ型のブロッカーが出たら「設計の見直し」で打ち切る。今の打ち切り行も残る。"""
        self.assertIn("R ≥ 3 で、このラウンドのブロッカーのどれかが前のラウンドのブロッカーと同じ型", self.text)
        self.assertIn("打ち切り理由を「設計の見直し」として記録", self.text)
        # 今の「同一のブロッカー」と R6 の打ち切りは残す
        self.assertIn("前のラウンドと同一のブロッカーが再出現", self.text)
        self.assertIn("R = 6 かつブロッカーが1件以上なら", self.text)

    def test_design_review_report_reason_and_section(self):
        """理由の行は「設計の見直し: 」で始め、レポートのひな形に論点の節がある。"""
        self.assertIn("`理由:` の行を「設計の見直し: 」で始める", self.text)
        self.assertIn("### 設計を見直す論点（設計の見直しで打ち切ったときのみ）", self.text)
        self.assertIn("続いた型:", self.text)
        self.assertIn("作り方の候補", self.text)
        self.assertIn("別の言い回しで書き分けて", self.text)

    def test_unavailable_independent_review_is_not_mergeable(self):
        """独立レビューを実行できずに打ち切ったら、gates が通っていてもマージ非推奨にする。"""
        verdict = self.text.split("1. **マージ非推奨**", 1)[1].split("2. **条件付きマージ**", 1)[0]
        self.assertIn("独立レビューを実行できずに打ち切った", verdict)
        self.assertIn("gates が通っていても指摘ゼロとして扱わない", verdict)
        self.assertIn("R1 で 2 体のうち片方が動いて続けた場合は当たらない", verdict)

    def test_gate_repair_paths_are_in_next_round_scope(self):
        """gates の修復で変えたファイルも、次のラウンドの対象パスに入れる。"""
        target = self.text.split("## レビュー対象", 1)[1].split("## 準備", 1)[0]
        self.assertIn("フィックスと gates の修復の両方で記録したパス", target)
        self.assertIn("フィックスと quality gates の修復で実際に変更したファイル", self.text)
        self.assertIn("直前のフィックスと gates の修復の両方で記録した対象パスだけをレビューする", self.text)
        gates = self.text.split("### 5. 検証と正常終了判定", 1)[1].split("### 6.", 1)[0]
        self.assertIn("修復で変えたファイル（と安全性の確認に要る変更済みファイル）も次のラウンドの対象パスとして", gates)

    def test_follow_ups_without_beads_use_caller_tracker_or_block_merge(self):
        """Beads が使えなければ呼び出し元の指示で確保した追跡先だけを使い、無ければマージ非推奨にする。"""
        gates = self.text.split("### 5. 検証と正常終了判定", 1)[1].split("### 6.", 1)[0]
        self.assertIn("呼び出し元の指示で別の追跡先を確保できたもの", gates)
        self.assertIn("その ID か URL をログと終了時レポートに書く", gates)
        self.assertIn("それ以外は「追跡先なし」として終了時レポートの人間の最終確認へ書く", gates)
        verdict = self.text.split("1. **マージ非推奨**", 1)[1].split("2. **条件付きマージ**", 1)[0]
        self.assertIn("追跡先の無いフォローアップが 1 件でも残る", verdict)
        self.assertIn("追跡先を確保できないときは「追跡先の無いフォローアップ」と書く", self.text)
        self.assertIn("Beads <issue-id> または呼び出し元の指示で確保した追跡先の ID か URL（無ければ「追跡先なし」", self.text)

    def test_review_loop_has_no_github_issue_procedure(self):
        """review-loop 自身は GitHub issue を検索も作成もしない（書く相手を取り違える手順を持たない）。"""
        self.assertIn("課題をほかの場所（GitHub issue など）で探しも作りもしない", self.text)
        self.assertNotIn("gh issue", self.text)
        self.assertNotIn("git remote get-url", self.text)


if __name__ == "__main__":
    unittest.main()
