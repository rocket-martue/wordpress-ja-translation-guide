# AGENTS.md

このファイルは、このリポジトリ(`wordpress-ja-translation-guide`)で Claude Code を使って作業する際のプロジェクト固有の指示です。

## このリポジトリについて

[ja.wordpress.org 公式の翻訳ハンドブック](https://ja.wordpress.org/team/handbook/translation/)・[翻訳スタイルガイド](https://ja.wordpress.org/team/handbook/translation/translation-style-guide/)を反映した Claude Skill (`wordpress-ja-translation-guide`) のソースリポジトリです。

SKILL.md と references/ 一式を `.skill`(zip)としてパッケージ化し、Claude.ai または Claude Code にインストールして、WordPressプラグイン/テーマ/コアの日本語翻訳作業を支援するために使います。同じリポジトリを、Claude Code のプラグイン(とそのマーケットプレイス)としても読み込めます。

## ディレクトリ構成と各ファイルの役割

```
wordpress-ja-translation-guide/
├── AGENTS.md                          このファイル(リリースには含めない)
├── CLAUDE.md                          AGENTS.md を読み込む手元用のファイル(git に入れない。PC ごとに `@AGENTS.md` と書いて作る)
├── SKILL.md                           トリガー条件 + 要点のみ
├── README.md                          利用者向け説明(インストール・ビルド手順)
├── README.en.md                       README.md の英語要約版(開発者向けの詳細は README.md へリンク)
├── LICENSE                            GPL-2.0-or-later
├── .gitattributes                     GitHubのSource zipからAGENTS.md等を除外(export-ignore)
├── .gitignore                         手元だけのファイル(CLAUDE.md・docs/progress/)とビルド成果物を git から除外
├── .claude-plugin/                    Claude Code プラグインとして配るためのマニフェスト(.skillには同梱しない)
│   ├── plugin.json                    プラグインの定義。agents で assets/agents/ のファイルを名指しする
│   └── marketplace.json               このリポジトリをマーケットプレイスとして公開する定義(source は "./")
├── .github/
│   └── workflows/
│       └── release.yml                タグpush時に.skillをビルドしReleaseへ自動添付
├── scripts/
│   ├── package_skill.py               .skill生成スクリプト(標準ライブラリのみ。.skillには同梱しない)
│   ├── update_glossary.py             公式用語集を取得しglossary.mdを更新(.skillには同梱しない)
│   ├── fetch_po.py                    translate.wordpress.org から .po と Project Glossary を取得(.skillに同梱)
│   ├── apply_translations.py          翻訳結果を.poへ反映するランタイムツール(--blank で fuzzy 直し用の写しも作る。.skillに同梱)
│   ├── validate_po.py                 .poの規約違反チェックツール(.skillに同梱)
│   ├── fix_spacing.py                 半角英字と全角文字の間のスペースを機械挿入(.skillに同梱)
│   ├── po_chunk.py                    分担パイプライン①: 未翻訳の抽出・種別分類・チャンク分割・見本の添付(.skillに同梱)
│   ├── po_collect.py                  分担パイプライン②: 下訳JSONの回収とドラフト段階の機械チェック(.skillに同梱)
│   └── po_apply_loop.py               分担パイプライン③: --list → apply → validate の直列適用ループ(.skillに同梱)
├── tests/                             開発用(.skillには同梱しない)。python -m unittest discover -s tests
│   ├── test_cli.py / test_fetch_po.py / test_validate_po.py / test_orchestration.py / test_plugin_manifest.py
│   └── orchestration/                 分担パイプラインの回帰テスト(自前ハーネス run_all.py + fixtures/)
├── docs/
│   └── progress/                      進み具合の文書(手元だけ。git にも .skill にも入れない)
├── assets/
│   └── agents/
│       └── po-draft-translator.md     下訳専用サブエージェントの定義(プラグインでは自動登録。.skill では利用者が ~/.claude/agents/ にコピーする。.skillに同梱)
└── references/
    ├── notation-rules.md              全角半角・句読点・括弧・カギ括弧・カタカナ語・日付・プレースホルダー
    ├── word-choice-rules.md           訳語統一・文体・ブランド名・用語集の使い方
    ├── glossary.md                    公式用語集のスナップショット(表部分はupdate_glossary.pyが自動生成)
    ├── contribution-workflow.md       一括翻訳ワークフローとスクリプトの使い方(1.4 が分担パイプライン)
    ├── parallel-translation-workflow.md  Claude Code でサブエージェントに下訳を分担させる手順(Claude Code 限定のオプション)
    └── glossary-template.md           分担翻訳の前に作る共通訳語リストの型
```

## 用語集(references/glossary.md)の扱い

- `<!-- glossary:begin -->` 〜 `<!-- glossary:end -->` の**内側は自動生成**。手で書き換えず、`python scripts/update_glossary.py` で再生成する。マーカーの外側(前書き・使い方・「特に間違いやすい項目」)は手書きなので、スクリプトを実行しても消えない
- 表の内容は公式用語集の**転記のみ**。訳語や補足をこちらの判断で言い換えたり、独自のエントリーを足したりしない
- 用語集は不定期に更新される。リリース前に `python scripts/update_glossary.py --check` で差分の有無を確認する。リリースワークフローからは自動実行しない(タグを打った時点で外部サイトの内容が黙って配布物に混入するのを避けるため)

## 編集時の方針

- **一次情報は常に公式ページ**: ルールを追加・変更する際は、必ず ja.wordpress.org の公式ハンドブック・スタイルガイドの該当ページを確認してから反映する。記憶や推測で書き足さない
- **SKILL.mdは要点のみ**: 本体は500行程度を目安に収め、詳細・例文は `references/` に逃がす(progressive disclosure)。SKILL.mdに新しい詳細ルールを書きたくなったら、まず references/ のどのファイルに属すか考える
- **並列モードは Claude Code 限定のオプションとして書く**: `.skill` は Claude.ai(Desktop / Cowork)にも配るが、そこでは Agent ツールもエージェント定義の自動登録も無い。SKILL.md の直列ループを削らず、並列は「使えるなら」の追加として書く。Skill 単体にサブエージェント定義を同梱して自動登録させることはできない(それができるのはプラグインだけ)。`assets/agents/` の定義は 1 つだけ持ち、`.skill` ではコピーして使うテンプレ、プラグインでは `plugin.json` の `agents` から名指しして自動登録するもの、として両方に使う。エージェント名は入れ方で変わる(`po-draft-translator` / `wordpress-ja-translation-guide:po-draft-translator`)ので、手順には両方を書く
- **プラグインのためにファイルを複製・移動しない**: プラグインとして配るのに足すのは `.claude-plugin/` のマニフェストだけ。SKILL.md・`scripts/`・`assets/agents/` はルートの構成のまま読み込ませる(`.skill` との二重管理を避けるため)。`plugin.json` に `version` は書かない(書くと、その文字列を変えるまで利用者の更新が止まる。git 配布ではコミットで更新を判定させる)。`claude plugin validate .` は、`version` が無いことと(手元に置いている場合は)ルートに CLAUDE.md があることの 2 つを警告するが、どちらも意図どおりなので `--strict` は通さない
- **README.md を変えたら README.en.md の対応箇所も見る**: 英語版は要約版なので 1 対 1 では訳さない。概要・反映しているルール・使い方・注意事項に関わる変更は英語版にも反映し、開発者向けの細部(スクリプトのオプション・ルール表など)は README.md へのリンクで済ませる
- **references/ が300行を超えたら目次を付ける**: 現状はまだ収まっているが、増えてきたら冒頭に目次を追加する
- **核となる安全装置は絶対に弱めない**:
  - 「機械翻訳の精査義務」(SKILL.mdの最重要セクション)
  - 自信のない訳語を `[要確認]` として明示し、断定しない運用
  - 最終的な人間レビューを省略しない原則(SKILL.mdの「重要な注意」)
  - Import操作を無人で実行することを禁止する記述(references/contribution-workflow.md の「自動化してよい範囲 / してはいけない範囲」)
  - サブエージェントに `.po` を書かせない・`apply_translations.py` のインデックスを渡さない・`.po` を読ませない、の 3 点(SKILL.md「Claude Code でサブエージェントに下訳を分担させる場合」、references/parallel-translation-workflow.md、assets/agents/po-draft-translator.md「役割の境界」)
  これらを「簡潔にするため」「使いやすくするため」といった理由で削ったり弱めたりしない
- **個人情報・案件固有の情報を埋め込まない**: このリポジトリは公開・共有を前提にしている。個人の名前・環境情報や、特定クライアント案件の情報などはSKILL.md/references/に書かない。スクリプトの docstring・コメントも同じ(翻訳作業リポジトリ側の実測値・プラグイン名・日付・Issue 番号は持ち込まず、結論と既定値だけを書く)
- **`scripts/` を変更したら `python -m unittest discover -s tests` を通す**: `tests/orchestration/` は過去に踏んだ壊れ方の再現なので、分担パイプラインの不具合を直すときは再現するケースを先に足してから直す。3 本(`po_chunk.py` / `po_collect.py` / `po_apply_loop.py`)は同じディレクトリの `apply_translations.py` / `validate_po.py` を直接 import・実行する。private 関数(`_find_untranslated` / `_is_translated` / `_placeholders_compat` など)に依存しているので、それらを変えるときはこのテストで固定されていることを前提に扱う。`fetch_po.py` は `po_chunk.po_fields()` で `.po` を読むので、フィールドの分け方を変えると Import し忘れなどの判定にも効く(`tests/test_fetch_po.py`)

## リリース手順

1. `SKILL.md` または `references/*.md` を編集し、コミットして `git push origin main` する
2. (任意)内容を手元で確認したい場合は `python scripts/package_skill.py` で `dist/wordpress-ja-translation-guide.skill` を生成する(`dist/` と `*.skill` は `.gitignore` 対象なのでコミット不要。これはあくまで確認用で、リリースには使わない)
3. `git tag vX.Y.Z` でバージョンを切り、`git push origin vX.Y.Z`
4. タグの push をトリガーに GitHub Actions(`.github/workflows/release.yml`)が**タグの内容から** `.skill` をビルドし、Release を自動作成・添付する。手動で `.skill` を添付しない(作業ツリーの状態に依存した成果物を配布しないため)
5. Actions の実行結果と、Releases に `.skill` が添付されたことを確認する

## やってはいけないこと

- `dist/` や `*.skill` をリポジトリにコミットする(ビルド成果物のため `.gitignore` で除外している)
- 公式ページの裏取りなしに、翻訳ルールを推測で追加・変更する
- `AGENTS.md`(と手元の `CLAUDE.md`)をリリースに含める(`.skill` は `scripts/package_skill.py` の除外リスト、GitHub の Source code (zip/tar.gz) は `.gitattributes` の `export-ignore` で対応済み。どちらを編集する際もこの方針を維持する)
