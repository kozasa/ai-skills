#!/usr/bin/env python3
"""review-loop の R1 の 2 体 (Codex と Claude) が見つけた指摘を数える。

R1 ごとに ~/.review-loop/r1-sources.jsonl へ足した 1 行の記録を読み、
「Claude だけが見つけたブロッカー」の件数を主に出す。標準ライブラリだけで動く。
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import subprocess
import sys


DEFAULT_FILE = Path("~/.review-loop/r1-sources.jsonl")
STATES = ("ok", "failed", "skipped")
SOURCES = ("both", "codex", "claude")
CLASSES = ("blocker", "follow_up", "suggestion", "dismissed")
DEFAULT_EXCLUDE = ("a-craft",)
DEFAULT_STOP_BELOW = 2.0
UNKNOWN_REPO = "(不明)"
VERDICTS = ("本物", "本物でない", "不明")
# ログの 1 行目からブランチ名を拾う形。repo 名の後ろで最初に当たったものを使う。
BRANCH_PATTERN = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+")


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


def load_records(path: Path, since: date | None, until: date | None) -> tuple[list[dict], int]:
    """記録のファイルを読み、期間内の記録と壊れた行数を返す。

    入力: JSONL のパス、期間の始まりと終わり (どちらも含む・None なら絞らない)。
    出力: (期間内の記録の list, 壊れた行数)。
    分岐: ファイルが無ければ空。空行は飛ばし、壊れた行は数えずに壊れた行数に足す。
    """
    records: list[dict] = []
    broken = 0
    if not path.is_file():
        return records, broken
    with path.open(encoding="utf-8", errors="replace") as file:
        for line in file:
            if not line.strip():
                continue
            try:
                record = parse_record(line)
            except ValueError:
                # json.JSONDecodeError も ValueError の仲間なので、ここで一緒に数える。
                broken += 1
                continue
            if since is not None and record["day"] < since:
                continue
            if until is not None and record["day"] > until:
                continue
            records.append(record)
    return records, broken


def summarize(records: list[dict], broken: int) -> dict:
    """記録の list から、今までどおりの集計 (既存のキー) を作る。

    入力: load_records の記録と壊れた行数。
    出力: 回数・各体の状態の内訳・見つけた側 × 分類の件数・Claude だけのブロッカー数・壊れた行数の dict。
    """
    summary = {
        "rounds": 0,
        "status": {reviewer: {state: 0 for state in STATES} for reviewer in ("codex", "claude")},
        "findings": {source: {klass: 0 for klass in CLASSES} for source in SOURCES},
        "claude_only_blockers": 0,
        "broken_lines": broken,
    }
    for record in records:
        summary["rounds"] += 1
        for reviewer in ("codex", "claude"):
            summary["status"][reviewer][record[reviewer]] += 1
        for finding in record["findings"]:
            summary["findings"][finding["source"]][finding["class"]] += 1
    summary["claude_only_blockers"] = summary["findings"]["claude"]["blocker"]
    return summary


def tally(path: Path, since: date | None, until: date | None) -> dict:
    """記録のファイルを読み、期間内の R1 を数える (今までの入口)。

    入力: JSONL のパス、期間の始まりと終わり。
    出力: summarize と同じ dict。
    """
    return summarize(*load_records(path, since, until))


def repo_of(record: dict) -> str:
    """記録の repo を取り出す。文字列でない・空なら「(不明)」にする。"""
    repo = record.get("repo")
    return repo if isinstance(repo, str) and repo else UNKNOWN_REPO


def per_100(count: int, rounds: int) -> float | None:
    """R1 100 回あたりの件数を返す。R1 が 0 回なら None。"""
    return None if rounds == 0 else count / rounds * 100


def by_repo(records: list[dict]) -> dict:
    """リポジトリ別の内訳を作る。

    入力: 記録の list。
    出力: {repo: {"rounds": n, "claude_ok_rounds": n, "claude_only": {分類: n}, "blockers": {見つけた側: n}}}
          (repo 名の順)。claude_ok_rounds は Claude が ok だった R1 の回数。
    """
    result: dict = {}
    for record in records:
        entry = result.setdefault(repo_of(record), {
            "rounds": 0,
            "claude_ok_rounds": 0,
            "claude_only": {klass: 0 for klass in CLASSES},
            "blockers": {source: 0 for source in SOURCES},
        })
        entry["rounds"] += 1
        if record["claude"] == "ok":
            entry["claude_ok_rounds"] += 1
        for finding in record["findings"]:
            if finding["source"] == "claude":
                entry["claude_only"][finding["class"]] += 1
            if finding["class"] == "blocker":
                entry["blockers"][finding["source"]] += 1
    return dict(sorted(result.items()))


def claude_ok_rounds(records: list[dict]) -> int:
    """Claude が ok だった R1 の回数を数える (100 回あたり・1 回あたりの分母)。"""
    return sum(1 for record in records if record["claude"] == "ok")


def counts(records: list[dict]) -> dict:
    """R1 回数・Claude が ok だった回数・Claude だけのブロッカー数・100 回あたりを数える。

    入力: 記録の list (全部か、除く先を除いたもの)。
    出力: {"rounds", "claude_ok_rounds", "claude_only_blockers", "blockers_per_100"} の dict。
          blockers_per_100 の分母は Claude が ok だった R1 (skipped・failed の回は Claude が見ていないので数えない)。
    """
    ok_rounds = claude_ok_rounds(records)
    blockers = sum(
        1 for record in records for finding in record["findings"]
        if finding["source"] == "claude" and finding["class"] == "blocker"
    )
    return {
        "rounds": len(records),
        "claude_ok_rounds": ok_rounds,
        "claude_only_blockers": blockers,
        "blockers_per_100": per_100(blockers, ok_rounds),
    }


def effort(records: list[dict]) -> dict:
    """親が確かめる手間 (Claude だけの指摘を確かめた件数) を数える。

    入力: 記録の list。
    出力: 総数 (4 分類の和)・Claude が ok の R1 1 回あたり・dismissed の数と割合・ブロッカー 1 件あたりの dict。
          割り算の分母が 0 のときは None。1 回あたりの分母は Claude が ok の回 (Claude だけの指摘はその回にしか出ない)。
    """
    ok_rounds = claude_ok_rounds(records)
    by_class = {klass: 0 for klass in CLASSES}
    for record in records:
        for finding in record["findings"]:
            if finding["source"] == "claude":
                by_class[finding["class"]] += 1
    total = sum(by_class.values())
    return {
        "claude_only_checked": total,
        "per_round": None if ok_rounds == 0 else total / ok_rounds,
        "dismissed": by_class["dismissed"],
        "dismissed_ratio": None if total == 0 else by_class["dismissed"] / total,
        "per_blocker": None if by_class["blocker"] == 0 else total / by_class["blocker"],
    }


class GhError(Exception):
    """gh の呼び出しが失敗した・返事が JSON でないときの例外。"""


def run_gh(args: list[str]) -> object:
    """gh を 1 回呼び、JSON の返事を返す (テストはこの関数を差し替える)。

    入力: gh の後ろに付ける引数の list。
    出力: 返事を JSON として読んだもの。
    分岐: gh が無い・終了コードが 0 でない・JSON でないときは GhError。
    shell=True にせず、先頭が "gh" の引数の list で渡す。
    """
    try:
        completed = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GhError(str(error)) from error
    if completed.returncode != 0:
        raise GhError(completed.stderr.strip() or f"exit {completed.returncode}")
    try:
        return json.loads(completed.stdout)
    except ValueError as error:
        raise GhError("gh の返事が JSON でない") from error


def branch_from_log(log_path: object, repo: str) -> tuple[str | None, str]:
    """ログの 1 行目から、repo 名の後ろに来るブランチ名を取り出す。

    入力: 記録の log_path、repo 名。
    出力: (ブランチ名か None, 読めなかったときの理由)。
    分岐: ログが無い・読めない → (None, "ログが無い")。repo 名が無い・形に合う語が無い → (None, "ブランチが読めない")。
    """
    if not isinstance(log_path, str) or not log_path:
        return None, "ログが無い"
    try:
        with open(log_path, encoding="utf-8", errors="replace") as file:
            first = file.readline()
    except OSError:
        return None, "ログが無い"
    position = first.find(repo)
    if repo == UNKNOWN_REPO or position < 0:
        return None, "ブランチが読めない"
    match = BRANCH_PATTERN.search(first, position + len(repo))
    if match is None:
        return None, "ブランチが読めない"
    return match.group(0), ""


def find_revert(pr: dict, reverts: list) -> dict | None:
    """マージ済みの PR を取り消した PR を探す。

    入力: 対象の PR (number・mergedAt・mergeCommit)、"Revert" を含むマージ済みの PR の list。
    出力: 対象の PR より後にマージされ、タイトルか本文に #番号か merge commit の SHA を含む PR。無ければ None。
    """
    number_pattern = re.compile(rf"#{pr.get('number')}(?!\d)")
    oid = ((pr.get("mergeCommit") or {}).get("oid") or "").lower()
    merged_at = pr.get("mergedAt") or ""
    for revert in reverts:
        if not isinstance(revert, dict) or (revert.get("mergedAt") or "") <= merged_at:
            continue
        text = f"{revert.get('title') or ''}\n{revert.get('body') or ''}"
        if number_pattern.search(text) or (oid and oid[:7] in text.lower()):
            return revert
    return None


def judge_pr(prs: object, reverts_for_repo) -> tuple[str, str, str]:
    """ブランチの PR の一覧から、ブロッカーが本物かを決める。

    入力: gh pr list --head の返事、取り消しの PR の list を返す関数 (repo ごとに 1 回だけ gh を呼ぶため遅延にする)。
    出力: (判定, 理由, PR の URL)。
    分岐: マージ済みで取り消し無し → 本物。マージ済みで取り消し有り → 本物でない。
          閉じたままマージされていない → 本物でない。PR が無い・まだ開いている・取り消しの検索が失敗 → 不明。
    """
    if not isinstance(prs, list) or not [pr for pr in prs if isinstance(pr, dict)]:
        return "不明", "PR が見つからない", ""
    prs = [pr for pr in prs if isinstance(pr, dict)]
    merged = sorted((pr for pr in prs if pr.get("mergedAt")), key=lambda pr: pr["mergedAt"])
    if merged:
        pr = merged[-1]
        try:
            revert = find_revert(pr, reverts_for_repo())
        except GhError as error:
            return "不明", f"取り消しの検索に失敗: {error}", pr.get("url") or ""
        if revert is not None:
            return "本物でない", f"マージ後に取り消された (#{revert.get('number')})", pr.get("url") or ""
        return "本物", "マージ済み・取り消し無し", pr.get("url") or ""
    if any(pr.get("state") == "OPEN" for pr in prs):
        pr = next(pr for pr in prs if pr.get("state") == "OPEN")
        return "不明", "PR がまだ開いている", pr.get("url") or ""
    return "本物でない", "PR が閉じたままマージされていない", prs[-1].get("url") or ""


def check_prs(records: list[dict], owner: str) -> list[dict]:
    """Claude だけのブロッカーを 1 件ずつ、直した PR がマージ済みかで判定する。

    入力: 記録の list、GitHub の owner。
    出力: ブロッカーごとの {repo, branch, url, verdict, reason, summary, log_path} の list。
    gh はブランチごとに 1 回 (PR の検索)・repo ごとに 1 回 (取り消しの検索) だけ呼ぶ。
    """
    branch_cache: dict = {}
    pr_cache: dict = {}
    revert_cache: dict = {}
    rows: list[dict] = []
    for record in records:
        blockers = [f for f in record["findings"] if f["source"] == "claude" and f["class"] == "blocker"]
        if not blockers:
            continue
        repo = repo_of(record)
        log_path = record.get("log_path")
        key = (log_path if isinstance(log_path, str) else "", repo)
        if key not in branch_cache:
            branch_cache[key] = branch_from_log(log_path, repo)
        branch, reason = branch_cache[key]
        if branch is None:
            verdict, url = "不明", ""
        else:
            if (repo, branch) not in pr_cache:
                try:
                    pr_cache[(repo, branch)] = ("ok", run_gh([
                        "pr", "list", "--repo", f"{owner}/{repo}", "--head", branch, "--state", "all",
                        "--json", "number,state,mergedAt,url,mergeCommit",
                    ]))
                except GhError as error:
                    pr_cache[(repo, branch)] = ("error", str(error))
            status, payload = pr_cache[(repo, branch)]

            def reverts_for_repo(repo: str = repo) -> list:
                """repo の取り消しの PR を 1 回だけ gh で引く (失敗も覚えて同じ GhError を返す)。"""
                if repo not in revert_cache:
                    try:
                        revert_cache[repo] = ("ok", run_gh([
                            "pr", "list", "--repo", f"{owner}/{repo}", "--state", "merged",
                            "--search", "Revert in:title", "--limit", "200",
                            "--json", "number,title,body,mergedAt",
                        ]))
                    except GhError as error:
                        revert_cache[repo] = ("error", str(error))
                state, value = revert_cache[repo]
                if state == "error":
                    raise GhError(value)
                return value if isinstance(value, list) else []

            if status == "error":
                verdict, reason, url = "不明", f"gh が失敗: {payload}", ""
            else:
                verdict, reason, url = judge_pr(payload, reverts_for_repo)
        for finding in blockers:
            rows.append({
                "repo": repo,
                "branch": branch,
                "url": url,
                "verdict": verdict,
                "reason": reason,
                "summary": finding.get("summary") or "",
                "log_path": log_path if isinstance(log_path, str) else "",
            })
    return rows


def verdict_counts(rows: list[dict]) -> dict:
    """判定 (本物 / 本物でない / 不明) ごとの件数を数える。"""
    return {verdict: sum(1 for row in rows if row["verdict"] == verdict) for verdict in VERDICTS}


def load_misses(path: Path, since: date | None, until: date | None) -> list[dict] | None:
    """Orchestrator の misses.json から、期間に重なる週の行を取り出す。

    入力: misses.json のパス、期間の始まりと終わり (None なら絞らない)。
    出力: 期間に重なる週 (week は週の月曜。月曜〜日曜が期間と重なる) の行の list。
    分岐: ファイルが無い・JSON でない・形が違うときは警告を stderr に出して None。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data["rows"]
        if not isinstance(rows, list):
            raise ValueError("rows must be an array")
        picked = []
        for row in rows:
            week = date.fromisoformat(row["week"])
            if not isinstance(row["shape"], str) or not isinstance(row["rate"], str):
                raise ValueError("shape and rate must be strings")
            for key in ("total", "merged"):
                if isinstance(row[key], bool) or not isinstance(row[key], int):
                    raise ValueError(f"{key} must be an integer")
            if since is not None and week + timedelta(days=6) < since:
                continue
            if until is not None and week > until:
                continue
            picked.append({key: row[key] for key in ("week", "shape", "total", "merged", "rate")})
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"警告: misses.json を読めないので見逃しの節を飛ばします ({path}: {error})", file=sys.stderr)
        return None
    return picked


def decide(kept: dict, stop_below: float, pr_counts: dict | None) -> tuple[str, dict]:
    """やめる / 続ける / 決められない を決める。

    入力: 除く先を除いた counts、線 (100 回あたり)、本物の判定の件数 (--check-prs なしなら None)。
    出力: (判定の 1 行, 判定に使った率の dict)。
    分岐: R1 が 0 回・Claude が一度も ok でない → 決められない。
          率の分母はどれも Claude が ok だった R1 の回数。
          --check-prs なし → 全部を上限とした率が線未満なら やめる、そうでなければ 決められない。
          --check-prs あり → 不明を数えた率・数えない率が両方線未満なら やめる、両方線以上なら 続ける、分かれたら 決められない。
    """
    if kept["rounds"] == 0:
        return "判定: 決められない（R1 が 0 回）", {}
    ok_rounds = kept["claude_ok_rounds"]
    if ok_rounds == 0:
        return "判定: 決められない（Claude が一度も動いていない）", {}
    if pr_counts is None:
        upper = per_100(kept["claude_only_blockers"], ok_rounds)
        rates = {"upper": upper}
        if upper < stop_below:
            return "判定: やめる", rates
        return "判定: 決められない（--check-prs で本物を数える）", rates
    low = per_100(pr_counts["本物"], ok_rounds)
    high = per_100(pr_counts["本物"] + pr_counts["不明"], ok_rounds)
    rates = {"real": low, "real_with_unknown": high}
    if high < stop_below:
        return "判定: やめる", rates
    if low >= stop_below:
        return "判定: 続ける", rates
    return f"判定: 決められない（不明 {pr_counts['不明']} 件を人が見る）", rates


def fmt(value: float | None, digits: int = 1) -> str:
    """数を小数で出す。None なら「-」。"""
    return "-" if value is None else f"{value:.{digits}f}"


def effort_line(label: str, data: dict) -> str:
    """手間の 1 行を作る。"""
    ratio = "-" if data["dismissed_ratio"] is None else f"{data['dismissed_ratio'] * 100:.0f}%"
    return (f"  {label}: 確かめた {data['claude_only_checked']} 件 / Claude ok の R1 1 回あたり {fmt(data['per_round'])} 件"
            f" / dismissed {data['dismissed']} 件 ({ratio}) / ブロッカー 1 件あたり {fmt(data['per_blocker'])} 件")


def format_text(summary: dict, report: dict | None = None) -> str:
    """集計結果を人が読む文にする。

    入力: summarize の結果と、足した集計 (build_report の結果。None なら今までの文だけ)。
    出力: 複数行の文字列。report があれば最後の行が判定、その前が「Claude だけが見つけたブロッカー: N 件」。
    """
    lines = [f"R1 の回数: {summary['rounds']}"]
    for reviewer, label in (("codex", "Codex"), ("claude", "Claude")):
        status = " ".join(f"{state}={summary['status'][reviewer][state]}" for state in STATES)
        lines.append(f"{label} の状態: {status}")
    lines.append("見つけた側 × 分類:")
    for source in SOURCES:
        found = " ".join(f"{klass}={summary['findings'][source][klass]}" for klass in CLASSES)
        lines.append(f"  {source}: {found}")
    if report is not None:
        lines.extend(report_lines(report))
    lines.append(f"Claude だけが見つけたブロッカー: {summary['claude_only_blockers']} 件")
    if report is not None:
        lines.append(report["decision"])
    return "\n".join(lines)


def report_lines(report: dict) -> list[str]:
    """足した集計 (リポジトリ別・除く先・手間・本物の判定・見逃し) の行を作る。"""
    lines = ["リポジトリ別 (R1 回数 / Claude ok の回数 / Claude だけの分類 / ブロッカーの見つけた側):"]
    for repo, entry in report["by_repo"].items():
        claude_only = " ".join(f"{klass}={entry['claude_only'][klass]}" for klass in CLASSES)
        blockers = " ".join(f"{source}={entry['blockers'][source]}" for source in SOURCES)
        lines.append(f"  {repo}: R1={entry['rounds']} / Claude ok={entry['claude_ok_rounds']} / {claude_only} / blocker {blockers}")
    excluded = ", ".join(report["excluded_repos"]) or "なし"
    for label, data in (("全部", report["all"]), (f"除く先 ({excluded}) を除く", report["kept"])):
        lines.append(f"{label}: R1 {data['rounds']} 回（Claude ok {data['claude_ok_rounds']} 回）"
                     f" / Claude だけのブロッカー {data['claude_only_blockers']} 件"
                     f" / Claude ok の R1 100 回あたり {fmt(data['blockers_per_100'])} 件")
    lines.append("親が確かめる手間 (Claude だけの指摘。参考で、線には使わない):")
    lines.append(effort_line("全部", report["effort"]["all"]))
    lines.append(effort_line("除く先を除く", report["effort"]["kept"]))
    if report["pr_checks"] is not None:
        checks = report["pr_checks"]
        lines.append("Claude だけのブロッカーの本物の判定 (repo / ブランチ / PR / 判定 / 理由 / summary / ログ):")
        for row in checks["rows"]:
            lines.append(f"  {row['repo']} / {row['branch'] or '-'} / {row['url'] or '-'} / {row['verdict']}"
                         f" / {row['reason']} / {row['summary']} / {row['log_path'] or '-'}")
        for label, key in (("全部", "all"), ("除く先を除く", "kept")):
            found = " ".join(f"{verdict}={checks[key][verdict]}" for verdict in VERDICTS)
            lines.append(f"  件数 ({label}): {found}")
    if report["misses"] is not None:
        lines.append("Orchestrator の見逃し (misses.json。参考で、線には使わない):")
        shapes: dict = {}
        for row in report["misses"]:
            shapes.setdefault(row["shape"], []).append(row)
        if not shapes:
            lines.append("  期間に重なる週なし")
        for shape, rows in shapes.items():
            for row in rows:
                lines.append(f"  {shape} {row['week']}: total={row['total']} merged={row['merged']} rate={row['rate']}")
    rates = report["decision_rates"]
    line_text = fmt(report["stop_below"])
    if "upper" in rates:
        lines.append(f"線 {line_text} 件/Claude ok の R1 100 回 と比べる率: 上限 (本物の判定前) {fmt(rates['upper'])}")
    elif rates:
        lines.append(f"線 {line_text} 件/Claude ok の R1 100 回 と比べる率: 本物だけ {fmt(rates['real'])}"
                     f" / 不明も本物に数える {fmt(rates['real_with_unknown'])}")
    return lines


def build_report(records: list[dict], exclude: list[str], stop_below: float,
                 owner: str | None, misses: list[dict] | None) -> dict:
    """足した集計をまとめる。

    入力: 記録の list、除く repo、線、gh の owner (None なら本物の判定をしない)、misses の行 (None なら節なし)。
    出力: by_repo・excluded_repos・all・kept・effort・pr_checks・misses・decision などの dict。
    """
    kept_records = [record for record in records if repo_of(record) not in exclude]
    pr_checks = None
    pr_counts = None
    if owner is not None:
        rows = check_prs(records, owner)
        kept_rows = [row for row in rows if row["repo"] not in exclude]
        pr_counts = verdict_counts(kept_rows)
        pr_checks = {"rows": rows, "all": verdict_counts(rows), "kept": pr_counts}
    kept = counts(kept_records)
    decision, rates = decide(kept, stop_below, pr_counts)
    return {
        "by_repo": by_repo(records),
        "excluded_repos": list(exclude),
        "all": counts(records),
        "kept": kept,
        "effort": {"all": effort(records), "kept": effort(kept_records)},
        "pr_checks": pr_checks,
        "misses": misses,
        "stop_below": stop_below,
        "decision_rates": rates,
        "decision": decision,
    }


def main(argv: list[str] | None = None) -> int:
    """引数を読み、集計を文か JSON で出す。

    入力: --since / --until / --file / --json / --exclude-repo / --stop-below / --check-prs / --gh-owner / --misses。
    出力: 終了コード 0 (ファイルが無いときも 0)。壊れた行があれば件数を stderr に警告する。
    分岐: --check-prs に --gh-owner が無ければ使い方の誤り (終了コード 2)。
    """
    parser = argparse.ArgumentParser(description="Count review-loop R1 findings by reviewer")
    parser.add_argument("--since", type=parse_day, help="この日 (YYYY-MM-DD) 以降の記録だけ数える")
    parser.add_argument("--until", type=parse_day, help="この日 (YYYY-MM-DD) までの記録だけ数える")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE,
                        help=f"記録の JSONL (既定: {DEFAULT_FILE})")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出す")
    parser.add_argument("--exclude-repo", action="append", metavar="NAME",
                        help=f"判定から除く repo (繰り返し可。1 回でも渡すと既定 {', '.join(DEFAULT_EXCLUDE)} を置き換える)")
    parser.add_argument("--stop-below", type=float, default=DEFAULT_STOP_BELOW,
                        help=f"やめる線: Claude が ok の R1 100 回あたりの本物のブロッカー数 (既定 {DEFAULT_STOP_BELOW})")
    parser.add_argument("--check-prs", action="store_true",
                        help="gh で直した PR を引き、Claude だけのブロッカーが本物かを判定する (ネットに出る)")
    parser.add_argument("--gh-owner", help="--check-prs で使う GitHub の owner")
    parser.add_argument("--misses", type=Path, help="Orchestrator の misses.json (参考として週ごとの見逃しを出す)")
    args = parser.parse_args(argv)
    if args.check_prs and not args.gh_owner:
        parser.error("--check-prs には --gh-owner が要ります")

    records, broken = load_records(args.file.expanduser(), args.since, args.until)
    summary = summarize(records, broken)
    if summary["broken_lines"]:
        print(f"警告: 壊れた行を {summary['broken_lines']} 行飛ばしました", file=sys.stderr)
    misses = None if args.misses is None else load_misses(args.misses.expanduser(), args.since, args.until)
    exclude = args.exclude_repo if args.exclude_repo is not None else list(DEFAULT_EXCLUDE)
    report = build_report(records, exclude, args.stop_below,
                          args.gh_owner if args.check_prs else None, misses)
    if args.json:
        print(json.dumps({**summary, **report}, ensure_ascii=False, indent=2))
    else:
        print(format_text(summary, report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
