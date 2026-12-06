import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TALLY = Path(__file__).parents[1] / "scripts" / "r1_tally.py"


def record(ts, codex="ok", claude="ok", findings=()):
    """r1-sources.jsonl の 1 行分の記録を作る。"""
    return {
        "ts": ts,
        "repo": "sample",
        "log_path": "/tmp/review-loop/log.md",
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


if __name__ == "__main__":
    unittest.main()
