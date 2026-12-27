# wordpress-ja-translation-guide

日本語 | [English](./README.en.md)

WordPress コア・プラグイン・テーマの文字列を日本語に翻訳する際に、[ja.wordpress.org 公式の翻訳スタイルガイド](https://ja.wordpress.org/team/handbook/translation/) に沿った表記を保つための [Claude Skill](https://www.anthropic.com/news/skills) です。

`.po` / `.pot` ファイルの翻訳、既存の日本語訳のレビュー、[translate.wordpress.org](https://translate.wordpress.org/) への提案やPTE(Project Translation Editor)としてのインポート前チェックなど、WordPress日本語ローカライズ作業全般で利用できます。

## このSkillが反映しているルール

ja.wordpress.org 公式の[翻訳ハンドブック](https://ja.wordpress.org/team/handbook/translation/)・[翻訳スタイルガイド](https://ja.wordpress.org/team/handbook/translation/translation-style-guide/)の内容を反映しています。

- 機械翻訳は精査せずに提案・インポートしない(公式ハンドブックの明記事項。提案が一括拒否される原因になる)
- 「分かりやすさ・独自性・現代的であること」という翻訳方針
- 全角半角・句読点・括弧・カギ括弧の使い方
- カタカナ語の長音記号ルール、中点「・」の扱い
- 受動態を避ける、"View XX"→「〜を表示」など訳語統一ルール
- プレースホルダー(`%s` `%d` `%1$s` など)の数・種類を原文と完全一致させる
- テーマ名・プラグイン名・「WordPress」表記・確定済みの機能名は翻訳しない
- 公式用語集の全エントリー(取得日時点のスナップショット)の収録と、Consistency Toolへの参照
- 用語選択に確信が持てない箇所は `[要確認]` として明示し、断定しない
- `.po`形式での出力フォーマットを維持
- **一括翻訳ワークフロー**: `scripts/apply_translations.py` によるバッチ書き込みと、`scripts/validate_po.py` による機械チェックを組み合わせた大量翻訳の手順。数百件規模を複数の訳者に分担するための `po_chunk.py` / `po_collect.py` / `po_apply_loop.py` と、translate.wordpress.org から `.po` と用語集を取得する `fetch_po.py` も同梱

詳細なルールと例は以下を参照してください:

- [`references/notation-rules.md`](./references/notation-rules.md) — 全角半角・句読点・括弧・カタカナ語の長音記号・日付・プレースホルダー
- [`references/word-choice-rules.md`](./references/word-choice-rules.md) — 訳語統一・文体ルール・ブランド名・用語集の使い方
- [`references/glossary.md`](./references/glossary.md) — [公式用語集](https://translate.wordpress.org/locale/ja/default/glossary/)全エントリーのスナップショット(英語・品詞・日本語訳・補足。取得日と収録件数はファイル冒頭に記載)
- [`references/contribution-workflow.md`](./references/contribution-workflow.md) — 一括翻訳ワークフローとスクリプトの使い方、自動化してよい範囲・してはいけない範囲
- [`references/parallel-translation-workflow.md`](./references/parallel-translation-workflow.md) — Claude Code でサブエージェントに下訳を分担させる手順(フェーズ①〜④・トラブルシューティング)
- [`references/glossary-template.md`](./references/glossary-template.md) — 分担翻訳の前に作るプロジェクト共通訳語リストの型

## 使い方

同梱のスクリプトを動かすには、Python 3.10 以降が必要です(標準ライブラリのみで動作、追加インストール不要)。

### .po ファイルのダウンロード

`scripts/fetch_po.py` を使うと、未翻訳・fuzzy・翻訳済みの `.po` と、プロジェクトの用語集(Project Glossary)を、画面を操作せずにまとめて取得できます(詳細は[後述](#po-と用語集の取得-fetch_popy))。Skill を使う場合は、「このプラグインの .po をダウンロードして」のように依頼します。

```bash
python scripts/fetch_po.py wp-plugins/{slug}/stable wp-plugins/{slug}/stable-readme --dir "path/to/folder"
```

取得できたら、[取得したあとの手順](#取得したあとの手順)に進みます。

画面から手で落とす場合は、次の手順です。

1. [translate.wordpress.org](https://translate.wordpress.org/) で翻訳対象のプロジェクトを開く
2. 「Japanese」を選択
3. Stable または Stable Readme のいずれかを選択
4. Untranslated をクリックして未翻訳のものだけを表示する
5. ページ最下部までスクロールし、「all current」を「only matching the filter」に変更してから「Export」をクリックして .po ファイルをダウンロードする

### 取得したあとの手順

スクリプトで取得した場合も、画面から手で落とした場合も、ここからは同じです。

1. 取得した未翻訳の .po ファイルの翻訳をAIに依頼する(fuzzy の .po は、先に[訳を空にした写し](#fuzzy-の直し-apply_translationspy---blank)を作ってから依頼する)
2. 翻訳結果を確認し、必要に応じて修正する
3. `python scripts/validate_po.py path/to/ja.po --check-terminal` で機械的に検出できるルール違反がないかチェックする(詳細は[後述](#翻訳品質チェック-validate_popy))
4. 翻訳後の .po ファイルは translate.wordpress.org のページ最下部にある「Import Translations」からアップロードする

### インストール方法の選び方

| 使う環境 | 入れ方 |
|---|---|
| Claude Code | [プラグイン](#claude-code-のプラグインとしてインストールする場合)(おすすめ)。下訳用のサブエージェントも自動で登録されます |
| Claude.ai (Desktop / Cowork) | [`.skill` ファイル](#skillファイルからインストールする場合) |

Claude Code では、`.skill` ファイルや [Skills ディレクトリへの配置](#skills-ディレクトリに配置する場合claude-code)でも使えます。プラグインと併用すると、Skill とサブエージェントが二重に登録されるので、入れ方はどれか 1 つにしてください。

どの入れ方でも、WordPress翻訳に関する依頼をすると、自動的にこのSkillが参照されます。

### Claude Code のプラグインとしてインストールする場合

このリポジトリは、Claude Code のプラグイン(とそのマーケットプレイス)としても読み込めます。Claude Code の中で次を実行してください。

```
/plugin marketplace add rocket-martue/wordpress-ja-translation-guide
/plugin install wordpress-ja-translation-guide@wordpress-ja-translation-guide
```

Claude Code 2.1.275 以降では、1 行でも入れられます。

```
/plugin install wordpress-ja-translation-guide --marketplace rocket-martue/wordpress-ja-translation-guide
```

- プラグインとして入れた場合、Skill の名前は `wordpress-ja-translation-guide:wordpress-ja-translation-guide`、サブエージェントの名前は `wordpress-ja-translation-guide:po-draft-translator` になります(プラグイン名が前に付きます)
- バージョン番号は付けていません。更新はコミット単位で反映されます
- 動作を確認しているのは Claude Code です。Claude.ai(Desktop / Cowork)では、下の `.skill` を使ってください

### .skillファイルからインストールする場合

このリポジトリの [Releases](../../releases) (または直接配布されたファイル)から `wordpress-ja-translation-guide.skill` を入手し、Claude にインストールしてください。

### Skills ディレクトリに配置する場合(Claude Code)

このリポジトリをダウンロードまたは `git clone` し、`wordpress-ja-translation-guide/` フォルダを Skills ディレクトリ(`~/.claude/skills/`)に配置してください。

### Claude Code でサブエージェント並列を使う場合

未翻訳が多い `.po` では、下訳の生成だけをサブエージェントに並列で任せられます(書き込みと validate はメインが直列で行います)。下訳専用のエージェント定義 [`assets/agents/po-draft-translator.md`](./assets/agents/po-draft-translator.md) を同梱しています。

プラグインとして入れた場合は、定義は自動で登録されるので、コピーは要りません。`.skill` として入れた場合や Skills ディレクトリに置いた場合は、Skill 単体では自動登録されないため、一度だけ Claude Code のエージェントディレクトリにコピーしてください。

```bash
cp ~/.claude/skills/wordpress-ja-translation-guide/assets/agents/po-draft-translator.md ~/.claude/agents/
```

手順は [`references/parallel-translation-workflow.md`](./references/parallel-translation-workflow.md) にあります。Agent ツールが無い環境(Claude.ai の Desktop / Cowork など)では、この節は使えないため、SKILL.md の直列ループで進みます。並列化しても人間による目視レビューと手動 Import は省略できません。

## 注意事項

- [`references/glossary.md`](./references/glossary.md) に収録している公式用語集は、**取得日時点のスナップショット**です。用語集は更新され続けるため、[公式ページ](https://translate.wordpress.org/locale/ja/default/glossary/)と食い違う場合は公式ページが正しい内容になります。用語集に無い語や判断に迷う訳語は `[要確認]` として明示される設計です
- このSkillが生成する訳文は**ドラフト**です。`translate.wordpress.org` への反映(提案・インポートいずれも)は、必ず人間によるレビューを経てから行ってください

## 開発者向け: .skillファイルの生成方法

`.skill`ファイルはビルド成果物のため、このリポジトリにはコミットされていません(`.gitignore`で除外)。配布用の`.skill`は、`vX.Y.Z` 形式のタグをpushすると GitHub Actions(`.github/workflows/release.yml`)がタグの内容からビルドし、[Releases](../../releases)に自動で添付します。以下のスクリプトは、手元で内容を確認したいときに使ってください。

### 必要なもの

- `package_skill.py` だけなら Python 3.8 以降(標準ライブラリのみで動作、追加インストール不要)。ほかのスクリプトとテストには Python 3.10 以降が必要です

### 生成コマンド

```bash
python scripts/package_skill.py
```

`dist/wordpress-ja-translation-guide.skill` が生成されます。出力先を変えたい場合は `-o` オプションで指定できます。

```bash
python scripts/package_skill.py -o dist
```

### スクリプトがやっていること

- `SKILL.md` の存在と、frontmatter(`name` / `description`)が正しく書かれているかを検証
- `.git` / `.github` / `dist` / `docs` / `__pycache__` / `AGENTS.md` / `CLAUDE.md` / `package_skill.py` / `update_glossary.py` など配布に不要なファイルを除外しつつ、リポジトリ全体を `wordpress-ja-translation-guide/` フォルダごとzip化(`assets/` は同梱。`scripts/` 内の `apply_translations.py`・`validate_po.py`・`fix_spacing.py`・`po_chunk.py`・`po_collect.py`・`po_apply_loop.py`・`fetch_po.py` はSKILL.mdや references が参照するランタイムツールのため同梱。`tests/` は除外)

### 用語集の更新: update_glossary.py

[公式用語集](https://translate.wordpress.org/locale/ja/default/glossary/)を取得し、[`references/glossary.md`](./references/glossary.md) の表を最新の内容に差し替えます(前書き・使い方などの手書き部分は変更されません)。

```bash
python scripts/update_glossary.py          # 取得して references/glossary.md を更新
python scripts/update_glossary.py --check  # 差分があれば終了コード1(更新漏れの確認用)
```

用語集は不定期に更新されるため、リリース前に `--check` を実行して差分の有無を確認することを推奨します。リリースワークフローからは自動実行していません(タグを打った時点で外部サイトの内容が黙って配布物に混入するのを避けるためです)。

### .po と用語集の取得: fetch_po.py

translate.wordpress.org の公開エクスポートから、日本語の `.po`(`*-untranslated.po` / `*-fuzzy.po` / `*-translated.po`)と Project Glossary の `*-glossary.csv` を取得します。ログインは使わず、Import(アップロード)はしません。プラグインの用語集は、指定した側(stable / dev)に無ければ、もう片方から取ります。

```bash
python scripts/fetch_po.py wp-plugins/{slug}/stable wp-plugins/{slug}/stable-readme --dir "path/to/folder"
python scripts/fetch_po.py wp-plugins/{slug}/stable --dir "path/to/check-folder" --waiting   # waiting の .po も保存する
python scripts/fetch_po.py wp-plugins/{slug}/stable --counts   # 件数だけを見る(何も書かない)
```

`--waiting` を付けると、承認待ちの訳も `*-waiting.po` に保存します(Import した訳がサイトに入ったかを見比べる用。`--waiting` なしで取り直すと、前のファイルは古いまま残ります)。見比べるときは、手元とは別のフォルダを `--dir` に指定してください(同じフォルダだと、手元の `-untranslated.po` などがサイトの内容に置き換わり、見比べる相手が無くなります)。changesrequested は取りません。`-translated.po` の更新で同じ原文の訳が手元と違うときと、違う名前の用語集(stable / dev)が手元に残っているときと、git で確かめられない `-fuzzy.po` の上書きで、翻訳済みの原文の手元だけの訳が残らなくなるときは、「注意」を出して続けます。

プロジェクトは、翻訳ページの URL の `projects/` に続く部分で指定します(`wp-themes/{slug}`、`meta/wordcamp`、`wp/dev` なども指定できます)。

全部の取得と確認が済んでから、まとめて置き換えます(エントリーの並び順だけが違う `.po` は書き換えません)。git で元に戻せない変更がある(`unsaved`。git の管理外などでは、サイトに無い訳や用語集の行がある)、手元で訳した原文がサイトに残っている(`unimported`)、手元の用語集にだけある原語がある(`local-terms`)ときは、上書きせずに止まります。何が失われるかを確かめたうえで上書きするときは、`--force` に理由の名前を付けます(プロジェクト名より後ろに書きます)。

終了コードは、`0` = 完了、`1` = 取得・確認・書き込みの失敗、`2` = 引数の間違い、`3` = 停止です。詳しくは [`references/contribution-workflow.md`](./references/contribution-workflow.md) の「1.8」を参照してください。

### 翻訳品質チェック: validate_po.py

`.po` ファイルを Import する前に、機械的に検出できるルール違反を確認できます。

```bash
python scripts/validate_po.py path/to/ja.po
python scripts/validate_po.py "path/to/languages/*.po"
python scripts/validate_po.py --errors-only path/to/ja.po
python scripts/validate_po.py --check-terminal path/to/ja.po
```

| ルールID | 重大度 | 内容 |
|---|---|---|
| `PH_MISMATCH` | ERROR | プレースホルダーの数・種類の不一致 |
| `BRAND_TRANSLITERATION` | ERROR | 「WordPress」の音訳(ワードプレス等) |
| `FULLWIDTH_DIGIT` | WARN | 全角数字(０-９) |
| `FULLWIDTH_ALPHA` | WARN | 全角英字(Ａ-Ｚ、ａ-ｚ) |
| `FULLWIDTH_PUNCT` | WARN | 全角感嘆符・疑問符(!?) |
| `NUM_SPACING` | WARN | 数量の数字・数値プレースホルダー(`%d`等)直後の不要なスペース |
| `NUM_SPACING_TOKEN` | WARN | 名前の一部になっている数字(バージョン番号・製品名・規格名など)の直後に半角スペースがない(例: `PHP 8.3以降` → `PHP 8.3 以降`) |
| `ALPHA_SPACING` | WARN | 半角英字と全角文字の間に半角スペースがない(例: `担当者のFacebook`) |
| `PUNCT_SPACING` | WARN | 日本語直後の `!` / `?` にスペースがない |
| `ELLIPSIS` | WARN | 省略記号にピリオド3個を使っている(`読み込み中...` → `読み込み中…`。公式規定外の #ja-docs 合意) |
| `WRITING_CONVENTION` | WARN | 「下さい」「全て」「既に」等の表記ゆれ |
| `TERMINAL` | WARN | 文末の記号が原文と対応していない(`--check-terminal` を付けたときだけ) |

`--check-terminal` は、文末の `.` `!` `?` `:` `…` が原文と対応しているかも検査します。意訳や略語のピリオドも指摘するため、既定では無効です。翻訳済みの訳が混ざった `.po` では既存訳の指摘も出るので、翻訳を始める前に一度実行して控え、今回書いた訳だけを直してください(詳細は [`references/contribution-workflow.md`](./references/contribution-workflow.md) の「1.2」)。

終了コードが `0` なら違反なし。`1` なら1件以上の違反あり(WARN も含む)。`--errors-only` は表示を ERROR に絞るだけで、終了コードは変わりません。CI 等に組み込む場合は、次の `--ignore` で、確認し終えて受け入れると決めたルールを除外してください。

`--ignore RULE` を付けると、指定したルールを表示・件数・終了コードのすべてから除外します。目視で確認し終えて受け入れると決めたルールを抑制し、残りの WARN に集中したいときに使います(例: `NUM_SPACING_TOKEN` が拾ったのが数量ばかりだった場合)。

`NUM_SPACING_TOKEN` は、公式スタイルガイド 1-9 の補足に合わせて指摘の向きが以前の版と逆になりました(以前: 名前の一部の数字の後ろのスペースを指摘。今: スペース漏れを指摘)。以前の版に合わせて `--ignore NUM_SPACING_TOKEN` を付けていた場合は外してください。

```bash
python scripts/validate_po.py --ignore NUM_SPACING_TOKEN path/to/ja.po
```

### fuzzy の直し: apply_translations.py --blank

状態を fuzzy に絞ってエクスポートした `.po` は、`#, fuzzy` フラグが付かず訳が入っているため、`--list` に出ません。`--blank` は、訳を空にした写し(`x-fuzzy.po` なら同じディレクトリの `x-fuzzy-blank.po`)を作ります。受け付けるのはファイル名が `-fuzzy.po` で終わるものだけです(翻訳済みの `.po` を渡すと正しい訳まで空になるため)。元のファイルは変えず、出力先が既にある場合や、`#, fuzzy` の付いたエントリーがある場合は作りません。翻訳エントリーが 0 件のときは、何も作らずに終わります(終了コード 0)。

```bash
python scripts/apply_translations.py path/to/x-fuzzy.po --blank
```

写しを通常のループで訳し直し、人間がレビューしてから手動で Import します。手順は [`references/contribution-workflow.md`](./references/contribution-workflow.md) の「1.7」を参照してください。

### スペースの自動挿入: fix_spacing.py

`ALPHA_SPACING` は件数が多くなりやすいため、`validate_po.py` と同じ検出ロジックで半角スペースを機械挿入するスクリプトを用意しています。

```bash
python scripts/fix_spacing.py path/to/ja.po           # dry-run(既定): 候補を表示するだけ
python scripts/fix_spacing.py path/to/ja.po --apply   # 実際に書き換える
```

```
path/to/ja.po:17  (5 箇所)
  - 拡張機能のAPIキーを取得するためには、MainWPのAPIキーが必要です。
  + 拡張機能の API キーを取得するためには、MainWP の API キーが必要です。
```

挿入するのは半角スペースだけで、訳語・文体の正しさは保証しません。`--apply` の後は必ず `validate_po.py` で再検証し、人間が目視レビューしてください。`msgid`・コメント・obsolete(`#~`)・ヘッダーエントリーには触れず、書き換え後に「スペース以外の内容が不変」「プレースホルダーの数・種類が不変」「HTMLタグ数が不変」を検証します。

### 分担パイプライン: po_chunk.py / po_collect.py / po_apply_loop.py

未翻訳が数百件を超える `.po` を、複数の訳者(人でも AI でも)に分担して下訳させるための 3 本です。未翻訳の抽出とチャンク分割(`po_chunk.py`)、下訳 JSON の回収とドラフト段階の機械チェック(`po_collect.py`。プレースホルダー・終端記号・全角記号・HTML タグ・数値プレースホルダーのスペース)、未翻訳一覧の取り直し(`--list` と同じ判定)→ apply → validate の直列適用(`po_apply_loop.py`)を担当します。訳者には `.po` を触らせず、チャンクファイルと訳語リストだけを渡す設計です。

```bash
python scripts/po_chunk.py path/to/ja.po --outdir .work/plugin-x --ref path/to/core-ja-translated.po
python scripts/po_collect.py --outdir .work/plugin-x
python scripts/po_apply_loop.py path/to/ja.po --outdir .work/plugin-x
```

3 本とも `apply_translations.py` / `validate_po.py` と同じディレクトリに置く前提で、`.po` への書き込みは `apply_translations.py` 経由でしか行いません。手順と下訳 JSON の形式、機械チェックの一覧は [`references/contribution-workflow.md`](./references/contribution-workflow.md) の「1.4」を参照してください。適用が完了しても、人間による目視レビューと手動 Import は省略できません。

### テスト

```bash
python -m unittest discover -s tests
```

`tests/` は標準ライブラリの unittest だけで動きます。`tests/orchestration/` には分担パイプラインの回帰テスト(過去に踏んだ壊れ方の再現。使い捨ての `.po` と作業ディレクトリでスクリプトを実際に走らせる)があり、`python tests/orchestration/run_all.py -v` で個別に確認できます。`scripts/` を変更したら通してください。

## 貢献

表記ルールの誤りや追加してほしいルールがあれば、Issue・Pull Requestを歓迎します。

## ライセンス

[GPL-2.0-or-later](./LICENSE)
