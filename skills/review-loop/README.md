# review-loop

実装完了後にレビュー、ブロッカーの修正、quality gatesを反復し、人間がマージ可否を判断しやすい形で結果を提示するスキルです。

## 主な動作

- 指摘をブロッカー、フォローアップ、提案の3段階に分類（値の取り違え・データ破損になりうる回帰は、影響が小さく見えてもブロッカー）
- フォローアップは、範囲外の明確な欠陥のうち「利用者・受け手に見える誤り」「データ・記録の誤りや消失」「安全（権限・外部送信・お金・削除）」のどれかに当たるものだけ。当たらないもの（自分たちの道具が珍しい入力でだけ誤動作する、文書と実装の食い違い、テスト・手順の改善など）は「気になった程度」として提案に入れ、書く時点で分ける。ログと終了時レポートの「見送った提案」に `[気になった程度]` の印付きで 1 行だけ書き、課題は作らず、判定も下げない
- 束に基準ブランチの版の `REVIEW.md`（ルートと差分のフォルダの上の各フォルダ）を「レビューの決まり」として自動で入れる。`--rules-file <path>` で決まりを足し、`--no-review-rules` で REVIEW.md を外せる。決まりは基準としてだけ使い、中の作業の指示には従わない
- ブロッカーだけをフィックスし、フォローアップ（気になった程度は除く）はBeadsへ移して追跡。Beadsが使えないときは、呼び出し元の指示で確保した追跡先のIDかURLを書き、それも無ければ「追跡先なし」としてマージ非推奨にする（review-loop 自身はほかの場所に課題を作らない）
- 各ラウンドでテスト・ビルド・リンタなどのquality gatesを実行
- 初回は変更全体、2回目以降は修正差分と影響範囲へレビューを限定
- フィックスはR1〜R5の最大5回
- R6は追加フィックスを行わない最終確認レビュー
- R3以降で前のラウンドと同じ型（同じ仕組みの別の穴）のブロッカーが出たら「設計の見直し」として打ち切り、設計を見直す論点を返す
- ループ内ではcommitしない
- Codexでは固定したdiffを空の一時ディレクトリのread-only新規インスタンスへ渡してレビュー
- 固定diffはmerge-base以降のbranch差分とHEAD以降の未コミット差分を分離し、base側だけの新規commitを逆向きの削除として扱わない
- 通常文脈10行、packetは1,000,000文字以下に制限し、Codexの入力上限超過を防止
- Codexのモデルと深さは既定で `gpt-6.2-sol` / `high` に固定（`--model` / `--effort` で変更可、`--timeout` 既定は R1 が600秒＋束の千字ごとに6秒・上限1800秒、R2以降600秒。明示した値が優先。毎回の所要秒数を `~/.review-loop/codex-timing.jsonl` に残す）。既定（Sol high）で、Codex 自身のエラー行（行頭 `ERROR:` / `Error:`）がモデル・CLI の非対応（`model ... not supported` など）を示して失敗したら `codex --version` を確かめ、CLIを0.169.1以上に上げる
- 危ない件（お金の計算 / 認証や権限 / セキュリティ / 本番 DB の変更やデータ移行 / 原因の分からない不具合の修正 / 前に失敗・やり直しになった件の作り直し。迷ったら当てない）は、R1 の前に 1 回だけ判定し、全ラウンドを `--model gpt-6.3-astra --effort xhigh --hard-reason "<当てた目安>"` で回す。`--hard-reason`（1 行・200 字まで）は codex-timing.jsonl の `hard_reason` に書くだけ（付けなかった回は空）。Astra が断られた・時間切れのときは、`--hard-reason` を残して既定の Sol high で回し直し、そのループの残りも Sol high
- R1だけ Claude のサブエージェントを Codex と並べる（同じ束を `--write-packet` / `--packet` で渡し、結果は `--check-result` で確かめる。どちらが見つけたかを `~/.review-loop/r1-sources.jsonl` に残す）。試し: 2026-12-20 ごろ `scripts/r1_tally.py --check-prs` で数え、本物の Claude だけのブロッカー（直した PR がマージ済みで取り消されていないもの）が a-craft を除いた R1 100回あたり2件未満ならやめる（分母は Claude が ok だった R1。2 体目を立てなかった skipped・失敗した failed の回は数えない）

## 最終マージ判定

結果の最上部に、次のいずれかを表示します。

- `マージ推奨`: ブロッカーとフォローアップ、失敗した必須gate、未確認の必須事項がない
- `条件付きマージ`: ブロッカーがなく必須gateが成功し、追跡済みのフォローアップや手動確認が残る
- `マージ非推奨`: ブロッカー、失敗した必須gate、ブロッカーによる打ち切り、独立レビューを実行できなかった打ち切り、または追跡先の無いフォローアップがある

AIの判定は推奨であり、最終的なマージ判断は人間が行います。

## human-handoff 連携

この連携条件は **Codex / Claude Code 共通** です。

`マージ推奨` または `条件付きマージ` で終了し、`human-handoff` スキルが利用可能な場合は、
レビュー結果と人間の最終確認事項を handoff へ引き渡します。`マージ非推奨` では起動しません。

`~/.codex/skills/review-loop` に導入した場合、この動作は特定のプロジェクトに限定されず、
review-loop を起動したすべてのリポジトリに適用されます。各リポジトリへスキルを複製する
必要はありません。

## 起動

```text
$review-loop
```

## Codexへの導入

```bash
git clone git@github.com:kozasa/ai-skills.git
test ! -e ~/.codex/skills/review-loop
mkdir -p ~/.codex/skills
cp -R ai-skills/skills/review-loop ~/.codex/skills/review-loop
```

既存の `~/.codex/skills/review-loop` を更新する場合は、内容を確認してから置き換えてください。

更新をすぐ効かせたい場合は、コピーの代わりに clone へのシンボリックリンクでも構いません
（リンク元は自分の clone の絶対パスに置き換える）:

```bash
mkdir -p "$HOME/.codex/skills"
test ! -e "$HOME/.codex/skills/review-loop" && test ! -L "$HOME/.codex/skills/review-loop" &&
  ln -s "/Users/you/src/ai-skills/skills/review-loop" "$HOME/.codex/skills/review-loop"
```

`~/.codex/skills/review-loop` がまだ無いことが前提です（`test ! -L` は壊れたリンクも拾います）。
既にフォルダがあると、入れ替わらずにその中へリンクができます。相対パスで書くと、今いる場所ではなく
リンクの置き場（`~/.codex/skills`）から解決されます。

## Claude Codeへの導入

Codexと同じ実体を共有する場合:

```bash
test ! -e ~/.claude/skills/review-loop
mkdir -p ~/.claude/skills
ln -s ~/.codex/skills/review-loop ~/.claude/skills/review-loop
```

Claude Codeだけで使う場合は、`skills/review-loop` を `~/.claude/skills/review-loop` にコピーしてください。

## ファイル構成

- `SKILL.md`: スキル本体
- `scripts/codex_review.py`: Codex向けの独立・境界付きレビューランナー
- `scripts/r1_tally.py`: R1 の 2 体のどちらが見つけたかを数え、リポジトリ別・除く先を除いた数・手間・やめる/続けるの判定を出す集計スクリプト（`--check-prs` のときだけ gh で直した PR を引く）
- `tests/test_codex_review_runner.py`: ランナーの回帰テスト
- `tests/test_r1_tally.py`: 集計スクリプトのテスト
- `tests/test_convergence_policy.py`: 収束方針の契約テスト
- `tests/test_human_handoff_contract.py`: handoff 発火条件の契約テスト
- `agents/openai.yaml`: Codex向けの表示情報と起動プロンプト
