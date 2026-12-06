#!/usr/bin/env python3
"""review-loop の R1 の 2 体 (Codex と Claude) が見つけた指摘を数える。

R1 ごとに ~/.review-loop/r1-sources.jsonl へ足した 1 行の記録を読み、
「Claude だけが見つけたブロッカー」の件数を主に出す。標準ライブラリだけで動く。
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import sys


DEFAULT_FILE = Path("~/.review-loop/r1-sources.jsonl")
STATES = ("ok", "failed", "skipped")
SOURCES = ("both", "codex", "claude")
CLASSES = ("blocker", "follow_up", "suggestion", "dismissed")


def parse_day(value: str) -> date:
    """--since / --until の YYYY-MM-DD を日付にする。

    入力: コマンドラインの文字列。
    出力: date。
    分岐: 形が違えば argparse の型エラーにする (終了コード 2)。
    """
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"YYYY-MM-DD で指定してください: {value!r}") from error


def record_day(ts: object) -> date:
    """記録の ts (ISO8601) から、書かれたままの日付を取り出す。

    入力: 記録の ts の値。
    出力: date (タイムゾーンは変換せず、ts に書かれた日付を使う)。
    分岐: 文字列でない・ISO8601 として読めないときは ValueError。
    """
    if not isinstance(ts, str):
        raise ValueError("ts must be a string")
    # Python 3.10 以前の fromisoformat は末尾の Z を読めないため +00:00 に置き換える。
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).date()


def parse_record(line: str) -> dict:
    """JSONL の 1 行を読み、数えられる形の記録かを確かめる。

    入力: 1 行の文字列。
    出力: 記録の dict (day キーに日付を足したもの)。
    分岐: JSON でない・必要なキーが無い・状態や見つけた側・分類が決まった値でないときは ValueError。
    """
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("record must be an object")
    day = record_day(data.get("ts"))
    for reviewer in ("codex", "claude"):
        if data.get(reviewer) not in STATES:
            raise ValueError(f"invalid {reviewer} state")
    findings = data.get("findings")
    if not isinstance(findings, list):
        raise ValueError("findings must be an array")
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("finding must be an object")
        if finding.get("source") not in SOURCES or finding.get("class") not in CLASSES:
            raise ValueError("invalid finding source or class")
    return {**data, "day": day}


def tally(path: Path, since: date | None, until: date | None) -> dict:
    """記録のファイルを読み、期間内の R1 を数える。

    入力: JSONL のパス、期間の始まりと終わり (どちらも含む・None なら絞らない)。
    出力: 回数・各体の状態の内訳・見つけた側 × 分類の件数・Claude だけのブロッカー数・壊れた行数の dict。
    分岐: ファイルが無ければ全部 0。空行は飛ばし、壊れた行は数えずに broken_lines に足す。
    """
    summary = {
        "rounds": 0,
        "status": {reviewer: {state: 0 for state in STATES} for reviewer in ("codex", "claude")},
        "findings": {source: {klass: 0 for klass in CLASSES} for source in SOURCES},
        "claude_only_blockers": 0,
        "broken_lines": 0,
    }
    if not path.is_file():
        return summary
    with path.open(encoding="utf-8", errors="replace") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                record = parse_record(line)
            except ValueError:
                # json.JSONDecodeError も ValueError の仲間なので、ここで一緒に数える。
                summary["broken_lines"] += 1
                continue
            if since is not None and record["day"] < since:
                continue
            if until is not None and record["day"] > until:
                continue
            summary["rounds"] += 1
            for reviewer in ("codex", "claude"):
                summary["status"][reviewer][record[reviewer]] += 1
            for finding in record["findings"]:
                summary["findings"][finding["source"]][finding["class"]] += 1
    summary["claude_only_blockers"] = summary["findings"]["claude"]["blocker"]
    return summary


def format_text(summary: dict) -> str:
    """集計結果を人が読む文にする。

    入力: tally の結果。
    出力: 複数行の文字列。最後の行が「Claude だけが見つけたブロッカー: N 件」。
    """
    lines = [f"R1 の回数: {summary['rounds']}"]
    for reviewer, label in (("codex", "Codex"), ("claude", "Claude")):
        counts = " ".join(f"{state}={summary['status'][reviewer][state]}" for state in STATES)
        lines.append(f"{label} の状態: {counts}")
    lines.append("見つけた側 × 分類:")
    for source in SOURCES:
        counts = " ".join(f"{klass}={summary['findings'][source][klass]}" for klass in CLASSES)
        lines.append(f"  {source}: {counts}")
    lines.append(f"Claude だけが見つけたブロッカー: {summary['claude_only_blockers']} 件")
    return "\n".join(lines)


def main() -> int:
    """引数を読み、集計を文か JSON で出す。

    入力: --since / --until / --file / --json。
    出力: 終了コード 0 (ファイルが無いときも 0)。壊れた行があれば件数を stderr に警告する。
    """
    parser = argparse.ArgumentParser(description="Count review-loop R1 findings by reviewer")
    parser.add_argument("--since", type=parse_day, help="この日 (YYYY-MM-DD) 以降の記録だけ数える")
    parser.add_argument("--until", type=parse_day, help="この日 (YYYY-MM-DD) までの記録だけ数える")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE,
                        help=f"記録の JSONL (既定: {DEFAULT_FILE})")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出す")
    args = parser.parse_args()

    summary = tally(args.file.expanduser(), args.since, args.until)
    if summary["broken_lines"]:
        print(f"警告: 壊れた行を {summary['broken_lines']} 行飛ばしました", file=sys.stderr)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_text(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
