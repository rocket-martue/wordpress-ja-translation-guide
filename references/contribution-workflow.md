# 一括翻訳ワークフローとスクリプトの使い方

[Polyglotsハンドブック / translate.wordpress.org (GlotPress)](https://make.wordpress.org/polyglots/handbook/translating/glotpress-translate-wordpress-org/)の「Importing External Files」に基づく。SKILL.mdの要点を補足する詳細資料。

## 目次

- 1. 翻訳作業の共通フロー / 1.1. apply_translations.py の使い方 / 1.2. validate_po.py の使い方 / 1.3. fix_spacing.py の使い方 / 1.4. 分担パイプライン(po_chunk.py / po_collect.py / po_apply_loop.py) / 1.5. Project Glossary を最初に読む / 1.6. 実ソースで文脈を確認する / 1.7. fuzzy を直す / 1.8. .po と用語集を取得する
- 2. 自動化してよい範囲 / してはいけない範囲

## 1. 翻訳作業の共通フロー

1. **差分検出**: 対象プロジェクトの未翻訳・fuzzy文字列を抽出する(SVN上の最新`.pot`との比較、またはtranslate.wordpress.org上のUntranslatedフィルタを利用)。translate.wordpress.org の `.po` はスクリプトで取得できる(「1.8」)。fuzzy の直し方は「1.7」
2. **既存訳の取得**: Exportリンクから、すでにCurrentになっている訳を取得し、表記統一の参考にする(「1.8」のスクリプトなら、`-translated.po` として一緒に取れる)
3. **下訳生成**: このSkillのルールに従って訳文ドラフトを生成する。訳し始める前に Project Glossary を確認し(「1.5」)、文脈に迷ったら実ソースを読む(「1.6」)
4. **`.po`ファイルへの書き込み**: 生の`.po`構文に`str_replace`で直接書き込もうとしない。`scripts/apply_translations.py`経由でバッチ書き込みする(詳細は「1.1」を参照)
5. **自動バリデーション**: プレースホルダー一致・ブランド名の未翻訳・表記ルール違反を機械的にチェックする(`scripts/validate_po.py` を使う)。**バッチ適用のたびに実行する**。ERROR が出た時点で原因バッチが特定でき、修正範囲が1バッチ分に収まる(「1.1」の運用ルールを参照)
6. **人間レビュー**: ユーザー本人が目視で確認・修正する(ここは省略不可)
7. **Import Translationsでアップロード**: `.po`をアップロードする(ステータスの選択肢は翻訳ページの表示に従う)

文字列の数が少ない場合は、Import Translationsを使わず、画面上の「Suggest」ボタンで1件ずつ提案する従来の方法でもよい。どちらの手段を使うかはユーザーの裁量に委ねる。

### 1.1. apply_translations.py の使い方(ステップ4の詳細)

> **スクリプトの場所**: このスクリプトは Skill の一部として配布されており、**SKILL.md と同じディレクトリ配下の `scripts/` にある**。
> 翻訳対象の WordPress プラグイン/テーマのディレクトリには存在しないので、Skill の場所からのフルパスで指定する。
> **動作要件: Python 3.10 以上**。
>
> ```bash
> # Claude Code にインストール済みの場合(標準の配置)
> python ~/.claude/skills/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po --list
>
> # リポジトリをクローンして使う場合
> python /path/to/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po --list
> ```
>
> 「このリポジトリにスクリプトは無い」と思っても、まず上記のSkillインストール先を確認すること。

生の`.po`構文に`str_replace`で書き込もうとすると、`msgstr ""`が大量に重複するため一意に特定できず、置換失敗やリトライが発生する。`scripts/apply_translations.py`経由でバッチ書き込みすることで、このコストを完全に除去できる。

```bash
# 未翻訳エントリーをインデックス付きで一覧表示(複数形エントリーは (plural) 付きで表示)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po --list
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po --list --start 0 --count 20

# バッチ書き込み(JSON ファイルまたはインライン JSON)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po translations.json
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po '{"0": "訳文A", "1": "訳文B"}'

# リポジトリをクローンして使う場合
python /path/to/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/ja.po --list
```

`--list` の `msgid` / `msgid_plural` は先頭 120 文字まで。切れたものには、引用符の外に `…(全 N 文字)` が付く(N は原文の長さ)。印のあるものは `.po` で全文を読んでから訳し、JSON の `msgid` にも全文を入れる。切れたままの `msgid` は照合できず、書き込まれない。旧形式の JSON は照合が無いので、途中までの原文で訳してもそのまま書き込まれる。

JSON の値は2形式あり、**msgid 照合付きのオブジェクト形式を推奨**する:

```jsonc
// 推奨: インデックス位置の msgid と照合し、ズレていれば msgid で書き込み先を
// 自動的に再解決する(一意に決まらない場合はエラーで停止し、誤爆しない)
{"0": {"msgid": "Save changes", "msgstr": "変更を保存"}}

// 旧形式: 照合なし。インデックスがズレていても検出できないため非推奨
{"0": "変更を保存"}
```

書き込み時にはプレースホルダー照合も行われ、msgid(複数形は `msgid_plural`)と訳文でプレースホルダーの数・種類が一致しないエントリーは書き込まれずにエラー報告される。

複数形(`msgid_plural`)エントリーは、書き込むと存在するすべての `msgstr[N]` 行に同じ訳文が入る(日本語は単数/複数を区別しないため)。

出力例:

```
✅ 20件書き込みました。進捗: 20/190 (10%), 残り 170件
次: python ~/.claude/skills/wordpress-ja-translation-guide/scripts/validate_po.py path/to/ja.po --check-terminal で検証してから次のバッチへ
```

**運用ルール(バッチループの標準形)**:

始める前に、`validate_po.py --check-terminal` を一度実行して既存の指摘を控える(翻訳済みが混ざった `.po` では、既存訳の指摘も出る)。修正するのは今回書いた訳だけにして、既存訳の指摘は直さずにユーザーに報告する。

1. **バッチを作る直前に必ず `--list` を取り直す**。インデックスは呼び出しごとに「その時点で未翻訳のエントリー」へ 0 から振り直されるため、書き込むたびにズレる。複数バッチ分の JSON を事前にまとめて作らない
2. 訳文を生成し、msgid 照合付きのオブジェクト形式 JSON を作り、スクリプトを呼び出してファイルに書き込む。書き込めたかどうかはスクリプトの出力で判断する
3. スクリプトが返す進捗と WARN / ERROR を確認する
4. **バッチ適用のたびに `validate_po.py --check-terminal` を実行し、ERROR が出たら次のバッチに進む前に修正する**(apply_translations.py と同じ場所にある。フルパスで呼ぶ)。今回書いた訳の WARN もここで目を通す
5. 未翻訳が無くなるまで 1 に戻る

スクリプトが利用できない環境では、1件ずつ逐次`str_replace`で書き込む。

### 1.2. validate_po.py の使い方

> **注**: `validate_po.py` も `apply_translations.py` と同じ場所(SKILL.md と同じディレクトリ配下の `scripts/`)にあります。翻訳対象プロジェクトのディレクトリには存在しないため、Skill の場所からのフルパスで呼び出してください。
> 完了確認・整合性チェックのために自前のチェックスクリプトをその場で書かず、**必ずこのスクリプトを使うこと**。
> 即興のチェックは表記ルール違反を拾えないうえ、チェック自体のバグでプレースホルダー欠落を見逃した実例がある。

```bash
# Claude Code (Skillインストール先)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/validate_po.py path/to/ja.po
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/validate_po.py "path/to/languages/*.po"
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/validate_po.py --errors-only path/to/ja.po  # ERROR のみ表示
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/validate_po.py --ignore NUM_SPACING_TOKEN path/to/ja.po  # 特定ルールを除外
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/validate_po.py --check-terminal path/to/ja.po  # 文末の記号も検査

# リポジトリをクローンして使う場合
python /path/to/wordpress-ja-translation-guide/scripts/validate_po.py path/to/ja.po
```

チェック項目と重大度:

| ルールID | 重大度 | 内容 |
|----------|--------|------|
| `PH_MISMATCH` | ERROR | プレースホルダーの数・種類の不一致 |
| `BRAND_TRANSLITERATION` | ERROR | 「WordPress」の音訳(ワードプレス等) |
| `FULLWIDTH_DIGIT` | WARN | 全角数字(０-９) |
| `FULLWIDTH_ALPHA` | WARN | 全角英字(Ａ-Ｚ、ａ-ｚ) |
| `FULLWIDTH_PUNCT` | WARN | 全角感嘆符・疑問符(！？) |
| `NUM_SPACING` | WARN | 数量の数字・数値プレースホルダー(`%d`等)直後の不要なスペース(`%s`は対象外、notation-rules.md 6-1参照) |
| `NUM_SPACING_TOKEN` | WARN | 名前の一部になっている数字(バージョン番号・製品名・規格名など)の直後に半角スペースがない(例: `PHP 8.3以降` → `PHP 8.3 以降`、`GPLv2のライセンス` → `GPLv2 のライセンス`。数量を拾った場合は修正不要。notation-rules.md 1-9 の補足参照) |
| `ALPHA_SPACING` | WARN | 半角英字と全角文字の間に半角スペースがない(例: `担当者のFacebook`。notation-rules.md 1-4参照) |
| `PUNCT_SPACING` | WARN | 日本語直後の ! / ? の前にスペースがない |
| `ELLIPSIS` | WARN | 省略記号にピリオド3個を使っている(`読み込み中...` → `読み込み中…`。公式規定外の #ja-docs 合意。notation-rules.md 7 参照) |
| `WRITING_CONVENTION` | WARN | 「下さい」「全て」「既に」等の表記ゆれ |
| `TERMINAL` | WARN | 文末の記号(`.` `!` `?` `:` `…`)が原文と対応していない。**`--check-terminal` を付けたときだけ**検査する(word-choice-rules.md 2-8、notation-rules.md 1-2 / 1-4 参照) |

ERROR が残った状態での Import は行わない。WARN は目視判断のうえ修正する。

`TERMINAL` は、複数形は `msgid_plural` で判定し、`[要確認: …]` と末尾の HTML タグは剥がして見る。閉じ括弧・引用符で終わる原文は判定しない。次のような訳は、直す必要がなくても指摘されることがあるので、1 件ずつ読んで判断する。

- 原文が `!` `?` で、訳文を「。」にした意訳(`Try again!` →「もう一度お試しください。」)
- 略語のピリオドで終わる原文(`etc.` など)
- 原文末尾の `&hellip;` を、訳文で「…」にしたもの
- 原文のまま残した訳
- 原文の末尾が `<key>` のような引数の表記(HTML タグとして剥がされ、その手前の記号で判定される)
- 文の途中で切れた断片(後ろに値やリンクが続く原文)

`--errors-only` と `--ignore` は用途が違う:

- `--errors-only` … 表示だけを ERROR に絞る。**終了コードには影響しない**(WARN しか残っていなくても 1 で終わる)
- `--ignore RULE` … 指定したルールを表示・件数サマリー・**終了コードのすべて**から除外する。目視で確認し終えて受け入れると決めたルールを黙らせ、残りの WARN に集中するために使う(例: `NUM_SPACING_TOKEN` が拾ったのが数量ばかりだった場合)。`NUM_SPACING_TOKEN` は以前の版と指摘の向きが逆になった(以前: 名前の一部の数字の後ろのスペースを指摘。今: スペース漏れを指摘)。以前の版に合わせて `--ignore NUM_SPACING_TOKEN` を付けていた場合は外す。複数指定・カンマ区切り可

末尾には合計に続けてルールID別の内訳が出るので、数千エントリー規模でも「どのルールが何件か」を先に把握してから仕分けに入れる。

### 1.3. fix_spacing.py の使い方

`ALPHA_SPACING`(半角英字と全角文字の間の必須スペース)は数が多くなりやすいため、機械挿入するスクリプトを用意している。`validate_po.py` と同じ検出ロジックを使う。

```bash
# dry-run(既定): 挿入候補を表示するだけでファイルは変更しない
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/fix_spacing.py path/to/ja.po

# 実際に書き換える
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/fix_spacing.py path/to/ja.po --apply
```

出力例:

```
path/to/ja.po:17  (5 箇所)
  - 拡張機能のAPIキーを取得するためには、MainWPのAPIキーが必要です。
  + 拡張機能の API キーを取得するためには、MainWP の API キーが必要です。
```

運用手順は **dry-run → 差分を目視 → `--apply` → `validate_po.py` で再検証 → 人間レビュー**。いきなり `--apply` しない。

- 挿入するのは半角スペースだけで、訳語・文体の正しさは一切保証しない(適用後の人間レビューを省略しない)
- `msgid` / コメント / obsolete(`#~`)/ ヘッダーエントリー(`Last-Translator` など)には触れない
- 書き換え後に「スペース以外の内容が不変」「プレースホルダーの数・種類が不変」「HTMLタグ数が不変」を検証し、1つでも破れた箇所は書き換えずに `[ERROR]` 報告する
- 終了コード: 0 = 対象なし / 1 = 対象あり(dry-run)・書き換え実施(`--apply`)/ 2 = エラー

### 1.4. 分担パイプライン(po_chunk.py / po_collect.py / po_apply_loop.py)

未翻訳が数百件を超えると、下訳を複数の訳者(人でも AI でも)に分担することになる。1.1 のバッチループを「準備(未翻訳の抽出と分割)」「回収(下訳の機械チェックとプール化)」「適用(`--list` → apply → validate の直列ループ)」に切り出したのが、この 3 本のスクリプト。場所は `apply_translations.py` と同じ `scripts/`(同じディレクトリのものを import・実行するので、3 本だけを別の場所へコピーしない)。

| スクリプト | 役割 | 終了コード |
|---|---|---|
| `po_chunk.py` | 未翻訳エントリーの抽出(`apply_translations.py --list` と同じ判定)、種別分類(readme の header / paragraph / list item、changelog、UI 文字列)、30 件または msgid 合計 3,000 字ごとの分割、既存訳の見本(`ref:` 行)と Project Glossary(`*-glossary.csv`)の添付、番号 → msgid の対応表 | 0 = 成功 |
| `po_collect.py` | 訳者が書いた下訳 JSON の回収、ドラフト段階の機械チェック(下表)、`pool.json`(適用対象)/ `hold.json`(`[要確認]` 付き)/ `manual.json`(msgctxt 違いで同じ msgid が複数あるもの)/ `missing.json`(未回収)/ `rework.json`(機械チェック NG)への振り分け、rework 用チャンクの生成 | 0 = 問題なし / 2 = 未回収あり / 3 = rework あり / 4 = ドラフトの形式エラー |
| `po_apply_loop.py` | `pool.json` を 20 件ずつ、未翻訳一覧の取り直し(`--list` と同じ判定)→ msgid 照合付き JSON → apply → `validate_po.py --errors-only` で直列適用。msgctxt 違いで同じ msgid が複数あるエントリーとプールに訳の無いエントリーは飛ばして先へ進む。書き込めなかったエントリーは `blocked.json` に落として次バッチから外す | 0 = 完了 / 2 = `.po` が読めない・apply が 1 件も書けない・validate が ERROR・`--max-batches` に達して未送信が残る、で中断 |

```bash
# ① 準備: 未翻訳を抽出してチャンクに分割(--ref は見本を引く翻訳済み .po。コア訳などを渡す)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/po_chunk.py path/to/ja.po --outdir .work/plugin-x --ref path/to/core-ja-translated.po
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/po_chunk.py path/to/ja.po --outdir .work/plugin-x --skip-low   # gp-priority: low(changelog 等)を除外

# ② 回収: 訳者が .work/plugin-x/drafts/translations_NN.json に書いた下訳を検証してプールにまとめる
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/po_collect.py --outdir .work/plugin-x

# ③ 適用: プールを .po に直列で流し込む(.po への書き込みは apply_translations.py 経由)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/po_apply_loop.py path/to/ja.po --outdir .work/plugin-x
```

訳者に渡すのは `chunks/chunk_NN.md`(1 エントリーが `### N [種別]` と `<<<MSGID` … `>>>MSGID` の形。`translators:` / `location:` / `ref:` 行と、末尾に Project Glossary が付く)と、プロジェクト共通の訳語リスト(`glossary-template.md` の型)だけ。訳者が Claude Code のサブエージェントなら、配り方・回収・仕上げの手順は `parallel-translation-workflow.md` にある。**訳者に `.po` を触らせず、`apply_translations.py` のインデックスも渡さない**(インデックスは適用のたびに振り直されるので、生成と適用の間に時間差があると必ずズレる。チャンク内の番号 `N` は別物で、`po_collect.py` が `chunks/chunk_NN.json` で msgid に戻す)。

訳者が書く下訳 JSON は、指定されたパスへ次の配列だけ:

```json
[
  {"n": 1, "id": "Save changes", "msgstr": "変更を保存"},
  {"n": 3, "id": "Active", "ctx": "Name for the CSS pseudo-class selector", "msgstr": "アクティブ"}
]
```

`n` はチャンクの `### N` の番号、`id` は msgid の先頭 30 文字(番号ズレ検出用)、`ctx` はそのエントリーに `msgctxt:` 行があるときだけ。訳せなかったものも `[要確認: …]` 付きで出す(欠落させない。欠落は `missing.json` に残り exit 2 になる)。

`po_collect.py` のドラフト段階の機械チェック(`validate_po.py` が apply 後にしか見ないものを、`.po` に入る前に弾く):

| チェック | 内容 | 根拠 |
|---|---|---|
| `PH_MISMATCH` | プレースホルダーの数・種類(`validate_po.py` と同じ判定。番号付きへの並べ替えは通る) | SKILL.md「プレースホルダー」 |
| `PH_NUM_SPACE` | `translators:` コメントから数値に置き換わると分かる `%s` 系プレースホルダーと日本語の間の半角スペース(`%2$s件中 %1$s件` → `%2$s件中%1$s件`)。`validate_po.py` の `NUM_SPACING` は `%d` 系しか見ない。バージョン番号(`version number`)は名前の一部の数字なので対象外(`PHP %s 以降` は通る) | notation-rules.md 6-1 |
| `FULLWIDTH` | 全角記号 `！？（）：；` | notation-rules.md 1-2 |
| `TERMINAL` | 終端記号は原文にあるものだけを写す。原文の `.` は「。」、`!` `?` は半角のまま直前に半角スペース、`:` は半角のまま、原文に無ければ付けない(判定は `validate_po.py --check-terminal` と同じ) | word-choice-rules.md 2-8、notation-rules.md 1-2 / 1-4 |
| `HTML_TAG` | HTML タグの種類・数・入れ子(翻訳対象の属性 `title` `alt` などは除いて比較) | SKILL.md「翻訳しないもの」 |
| `ID_MISMATCH` / `CTX_MISMATCH` | `id` / `ctx` が対応表の msgid / msgctxt と食い違う(番号ズレ) | — |

NG は `rework.json` に落ちて `chunks/rework_NN.md`(前回の下訳と NG の理由付き)が生成されるので、通常のチャンクと同じ手順で訳者に戻し、`po_collect.py` を再実行する。`hold.json` / `manual.json` / `blocked.json` に残ったものは人間が個別に判断する(`manual.json` は `apply_translations.py --list` の個別インデックスで 1 件ずつ適用する)。

運用上の注意:

- `drafts/` にドラフトが残っている作業ディレクトリでは `po_chunk.py` は止まる(作り直すと番号と msgid の対応が変わり、古いドラフトが別の msgid に付く)。作り直すなら `--force`(前世代を `backup-<時刻>/` に退避)か別の `--outdir`
- 原文に `100% free` のような裸の `%` があると `% f` がプレースホルダーとして誤検出され、構造上書き込めない。`pool.json` には残るが apply で `blocked.json` に落ちるので、訳案を添えて人間に渡す
- 3 本とも `.po` への書き込みは `apply_translations.py` をサブプロセスで呼ぶだけで、自前では書き戻さない
- `po_apply_loop.py` が完走しても「人間レビュー → 手動 Import」は残る(2 節)。スクリプトの末尾もそう案内する

### 1.5. Project Glossary を最初に読む

訳し始める前に、対象の `.po` と同じディレクトリに `*-glossary.csv`(そのプロジェクト専用の用語集。GlotPress からのエクスポート)があるか確かめ、あれば読む。無ければ「1.8」の方法で取得する(用語集の無いプロジェクトもある。プラグインは、開発版(dev)の名前の CSV になることがある)。

- 一般語(`override` `dimensions` のような普通の英単語)は、**Project Glossary(CSV) → `references/glossary.md`** の順に引く
- 既存訳が用語集と食い違うときは用語集に従う(既存訳は承認済みでも間違っていることがある)
- 製品固有の UI ラベル・機能名(メニュー項目、ボタン、設定名)は、同じプロジェクトの承認済み訳に揃える。Project Glossary と食い違ったら `[要確認]`

### 1.6. 実ソースで文脈を確認する

見出しか本文か、ボタンかツールチップかは `msgid` だけでは分からず、語尾がそこで決まる。迷ったら、`.po` の `#:` 行のパスを使って SVN の実ソースを読む。

| 種類 | 取得先 | version の調べ方 |
|---|---|---|
| プラグイン | `https://plugins.svn.wordpress.org/{slug}/tags/{version}/{path}`(開発版 `-dev` の `.po` と、Stable tag が `trunk` のプラグインは `tags/{version}/` の代わりに `trunk/`) | `trunk/readme.txt`(`README.txt` のこともある)の Stable tag |
| テーマ | `https://themes.svn.wordpress.org/{slug}/{version}/{path}` | `https://themes.svn.wordpress.org/{slug}/` の一覧 |
| コア | `https://core.svn.wordpress.org/trunk/{path}`(開発版以外は `trunk/` の代わりに `branches/{version}/`) | 翻訳対象のバージョン |

- `{slug}` はファイル名から取る(例: `wp-plugins-{slug}-stable-ja.po`)
- WordPress.org のサイト群(meta)は、決まった取得先を書けない
- 取得先が分からない、ファイルが見つからない、または外部のサイトに接続できない環境では、探し回らずに `[要確認]` にする
- `dist/*.js:2` のようなビルド済みファイルは、行番号が役に立たない。`msgid` で検索しても文脈が読めなければ `[要確認]` にする
- readme の `.po` には `#:` 行が無い。代わりに `#. Found in description list item.` のようなコメント行で、見出し・本文・箇条書きのどれかが分かる

### 1.7. fuzzy を直す

fuzzy の訳文は、単体では自然な日本語に見えることが多い。`msgid` と `msgstr` を**一語ずつ**突き合わせる。よくある壊れ方は次の 4 つ。この 4 つの中で機械で見つかるのは、4 つ目(`validate_po.py` の `PH_MISMATCH`)だけ。

- 原文から消えた語が、訳文に残っている
- 原文に足された語が、訳されていない
- 数値やバージョンが古い(原文は `PHP 8.1`、訳文は「7.2」)
- プレースホルダーの型が違う(原文は `%1$s`、訳文は `%1$d`)

`apply_translations.py --list` には、`#, fuzzy` の付いたエントリーは出ない。GlotPress で状態を fuzzy に絞ってエクスポートした `.po` は、フラグが付かず訳が入っているので、これも `--list` に出ない。そのまま Import すると、見直していない古い訳まで、選んだステータス(waiting / current)で取り込まれる(GlotPress 本体の挙動。translate.wordpress.org 独自の処理の影響は未確認)。そこで、訳を空にした写しを作り、1.1 のループに載せて直す。

1. 写しを作る。同じディレクトリに `x-fuzzy-blank.po` ができ、元の `x-fuzzy.po` は変わらない

   ```bash
   python ~/.claude/skills/wordpress-ja-translation-guide/scripts/apply_translations.py path/to/x-fuzzy.po --blank
   ```

   - 受け付けるのはファイル名が `-fuzzy.po` で終わるものだけ(大文字小文字は問わない。終了コード 2)。翻訳済みの `.po` を渡すと正しい訳まで空になるので、GlotPress で状態を fuzzy に絞ってエクスポートした `-fuzzy.po` を渡す
   - 出力先は選べない。既にあるときは上書きせずに止まる(終了コード 2)
   - 翻訳エントリーが 0 件なら、写しを作らずに終わる(終了コード 0)
   - `#, fuzzy` の付いたエントリーが 1 件でもあると、写しを作らずに止まる(終了コード 2)。翻訳済みと混ざった `.po` だと、正しい訳まで消えるため。GlotPress で状態を fuzzy に絞ってエクスポートし直す
   - エクスポートし直せない `.po`(手元で msgmerge したものなど)は、この手順の対象外。Poedit などの `.po` エディターで、突き合わせて直してからフラグを外す

2. 写しに対して、1.1 のループ(`--list` → 訳 → apply → `validate_po.py --check-terminal`)を回す。古い訳は元の `x-fuzzy.po` を読み、`msgid` と一語ずつ突き合わせる(`--list` で `…(全 N 文字)` の付いた `msgid` は途中で切れているので、元の `.po` で全文を読む)。古い訳を土台にして、原文とずれた所だけを直す(空から書き直すと、承認済みの言い回しまで変わりやすい)
3. 自信のない訳は、通常のループと同じく `[要確認: …]` を付けて書く。空のまま残るのは、まだ見ていないエントリーと、プレースホルダーの都合などで書き込めなかったエントリーだけにする。空のものは Import で飛ばされる(WordPress の `pomo/po.php` が空の訳を取り除き、GlotPress が読み飛ばす)
4. ループが終わったら、人間に渡す前に、元の `x-fuzzy.po` と写しの訳を並べ、変えるつもりのない所が変わっていないか見る
5. 人間がレビューして `[要確認` をすべて解消し、残っていないことを写しの検索で確かめてから、**写し(`x-fuzzy-blank.po`)のほうを**手動で Import する
6. 人間の Import が済んだのを確かめてから、写しを消す(残っていると、次の `--blank` が止まる)

### 1.8. .po と用語集を取得する

`scripts/fetch_po.py` は、translate.wordpress.org の公開エクスポートから、日本語の `.po`(未翻訳・fuzzy・翻訳済み)と Project Glossary の CSV を取得する。ログインは使わない。**取るだけで、Import はしない。** 場所は `apply_translations.py` と同じ `scripts/`(同じディレクトリの `po_chunk.py` を import するので、このファイルだけを別の場所へコピーしない)。Python 3.10 以上。

```bash
# UI と readme の .po、用語集を取得する
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/fetch_po.py wp-plugins/{slug}/stable wp-plugins/{slug}/stable-readme --dir "path/to/folder"

# waiting の .po も保存する(Import した訳がサイトに入ったかを見比べる。手元とは別のフォルダに取る)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/fetch_po.py wp-plugins/{slug}/stable --dir "path/to/check-folder" --waiting

# 状態ごとの件数だけを見る(何も書かない。--dir は要らない)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/fetch_po.py wp-plugins/{slug}/stable --counts

# 止まった理由を承知で上書きする(--force は、プロジェクト名より後ろに書く)
python ~/.claude/skills/wordpress-ja-translation-guide/scripts/fetch_po.py wp-plugins/{slug}/stable --dir "path/to/folder" --force unsaved
```

`--dir` のフォルダは、ユーザーの指定や、その作業場所の置き方に合わせる(無ければ作る)。

プロジェクトは、翻訳ページの URL の `https://translate.wordpress.org/projects/` に続く部分で指定する(複数指定できる)。

| 対象 | 指定 |
|---|---|
| プラグイン | `wp-plugins/{slug}/stable`(UI)と `wp-plugins/{slug}/stable-readme`(readme) |
| プラグインの開発版 | `wp-plugins/{slug}/dev` と `wp-plugins/{slug}/dev-readme` |
| テーマ | `wp-themes/{slug}` |
| WordPress.org のサイト群 | `meta/wordpress-org`、`meta/wordcamp` など |
| コア(開発版) | `wp/dev`。管理画面などは `wp/dev/admin` のように下位のプロジェクトに分かれている |

保存するファイルは次のとおり(名前の前半はサイトが返したもの)。

| ファイル | 中身 |
|---|---|
| `*-untranslated.po` | 未翻訳 |
| `*-fuzzy.po` | fuzzy(直し方は「1.7」) |
| `*-translated.po` | 翻訳済み(current) |
| `*-glossary.csv` | Project Glossary。あるプロジェクトだけで、`-readme` では取らない |
| `*-waiting.po` | 承認待ち(waiting)。`--waiting` を付けたときだけ |

- 0 件の状態も、ヘッダーだけの `.po` として保存する
- プラグインの用語集は stable と dev のどちらにあるか決まっていないので、指定した側に無ければもう片方から取り、どこから取ったかを出す。ファイル名はサイトが返したまま(dev から取れば `…-dev-ja-glossary.csv`)。テーマ・WordPress.org のサイト群・コアでは、指定したプロジェクトだけを見る。どこにも無いときは「用語集は無い」と出す
- waiting の `.po` は、`--waiting` を付けたときだけ保存する。Import した訳がサイトに正しく入ったかを、手元と見比べるためのもの。見比べるときは、手元とは別のフォルダを `--dir` に指定する(同じフォルダだと、Import 済みの手元の `-untranslated.po` などがサイトの内容に置き換わり、見比べる相手が無くなる。コミット済みなら git には残る)。取得と確認はほかの状態と同じで、件数のページで waiting を読めないときは失敗にする。0 件でもヘッダーだけの `.po` を保存し、`--counts` とは一緒に指定できない(終了コード 2)。`--waiting` なしで取り直すと、前に保存した `*-waiting.po` は古いまま残る
- changesrequested の `.po` は取らない。件数は `--counts` で見る
- `-translated.po` を更新するとき、同じ原文で手元とサイトの訳が違うものがあれば、「注意」で件数と例を出して続ける。原因は、手元で直して Import し忘れた、ほかの人がサイトで直した、Import 済みで承認待ち(waiting)のどれかがありえる。`--waiting` を付けると承認待ちを除いて数える(この実行で waiting を取って除いたあとは、承認待ちは原因に挙げない)。もう一度 Import する前に確かめる。手元の `-translated.po` に読めない行があるときは比べずに、その行番号を「注意」で出す。git の管理下なら、上書き前の内容は git で見られる
- `-fuzzy.po` を更新するとき、git で確かめられず(git の管理外など)、原文がサイトの翻訳済みにある手元だけの訳があれば、「注意」で件数と例を出して続ける。「1.7」のとおり写し(`-fuzzy-blank.po`)で直したのなら、残っているのは古い訳だけで、失うものは無い。`-fuzzy.po` を直接直していたのなら、その訳は置き換えで残らない。手元の `-fuzzy.po` に読めない行があるとき(`--force unsaved unimported` で通したとき)は比べずに、その行番号を「注意」で出す
- 訳者コメントと廃止エントリー(`#~`)は比べないので、git の管理外では、手元で足したものは上書きで消える
- 今回取った側と違う名前の用語集(stable / dev)が手元に残っているときも「注意」を出す(消さない)。`po_chunk.py` は同じフォルダの `*-glossary.csv` を全部読むので、用語集が 2 つあると古い訳語が下訳に混ざる。サイトに無いと分かった側は、手元だけの語が無いかを確かめ、ユーザーに確かめてから、消すか別の場所に移す。サイトにあるか確かめていない側は、もう片方のプロジェクトも指定して取ると分かる
- 全部の取得と確認が済んでから、まとめて置き換える。中身が変わらないファイル(改行コード、`.po` のエントリーの並び順、ヘッダーの日付・生成元だけの違いを含む)は書き換えない。サイトは取るたびにエントリーの順番が変わることがあるが、手元の順番は残る
- `.po` ではない内容が返ったとき(`.po` の後ろにエラー文が付くなど、読めない行があるときを含む。`msgid` の抜けた訳のように原文と結びつかない訳がある行も、手元・サイトとも「読めない行」に数える)、状態の絞り込みが効いていないとき、サイトの件数との差が大きいときは、失敗にする。小さな差は「注意: 件数が合わない」と出して続けるので、結果と一緒にユーザーに伝える

| 終了コード | 意味 |
|---|---|
| 0 | 完了 |
| 1 | 取得・確認・書き込みの失敗。手元のファイルは変えない(書き込みの途中で失敗して戻せなかったときは、ファイル名が出る)。HTTP 429(アクセスが多すぎる)のときだけ、待ってから同じ URL を 2 回までやり直す(待つ時間は応答の Retry-After の秒数、無ければ 30 秒。60 秒を超える指定なら待たない)。1 つの URL で最大 2 分ほど待つことがあるので、実行の制限時間(timeout)がある環境では長めにする。それでも断られたら、少し時間をおいてから実行し直す。ほかの失敗はやり直さない |
| 2 | 引数の間違い |
| 3 | 上書きすると困るものがあって停止。手元のファイルは変えない |

#### 止まったとき(終了コード 3)

出力の `[理由]` を見て対応する。

| 理由 | 何が起きているか | 対応 |
|---|---|---|
| `unsaved`(git で確かめられる場合) | 上書きするファイルが git で元に戻せない(未コミット・未追跡・ignore) | コミットしてから取り直すか、ユーザーに聞く |
| `unsaved`(git の管理外などの場合) | 手元の訳に、今回取った `.po` にも waiting にも無いものがあるか、手元の用語集 CSV に、サイトに同じ行が無いもの(訳や補足を直した行を含む)がある。手元の `-fuzzy.po` だけは、原文がサイトの翻訳済みにあるものを数えない(fuzzy を直して Import したあとは、古い訳がサイトに残らないため。数えなかった訳は「注意」で知らせる) | ユーザーに聞く。別のフォルダを `--dir` に指定すると手元が残る |
| `unimported` | 手元の `-untranslated.po` / `-fuzzy.po` / `-fuzzy-blank.po` で訳した原文が、サイトでは未翻訳か fuzzy のまま(Import し忘れの疑い)。翻訳済みか waiting に同じ訳があるものは除いている。サイトで却下された訳でも当たる(却下されると未翻訳に戻る) | 件数と例を見せて、Import が済んでいるかを聞く。もう一度 Import する前に、却下の理由を確かめる。`-fuzzy.po` は、ほかの人がサイトの fuzzy を直しただけでも当たる。同じ原文に複数の waiting があって自分の訳が見えない場合も当たる |
| `local-terms` | 手元の用語集 CSV に、サイトに無い原語がある。訳や補足だけの違いは、この理由では止まらない。git で元に戻せる場所ではサイトの内容になり、git の管理外などでは `unsaved` として止まる | 一覧を見せて、残すかを聞く |

**`--force` は、上書きで何が失われるかをユーザーに見せて、OK をもらってから使う。** 挙げた理由だけを通すので、ほかの理由が残っていれば止まる。取得や確認の失敗(終了コード 1)は、`--force` でも通らない。

- `-fuzzy-blank.po` は、変えも消しもしない。`-fuzzy.po` を更新したあとも残っていると知らせが出るので、Import が済んだのを確かめてから消す
- サイトに用語集が無く、手元に CSV があるときは、消さずに知らせる

#### 手で落とす

外部のサイトに接続できない環境や、スクリプトが失敗するときは、ユーザーにブラウザーで落としてもらう。

1. 翻訳ページ(`https://translate.wordpress.org/projects/{project}/ja/default/`)を開く
2. Untranslated / Fuzzy / Translated のいずれかで絞り込む
3. ページ最下部の「all current」を「only matching the filter」に変えて「Export」をクリックする
4. ファイル名に状態は付かないので、拡張子の前に `-untranslated` / `-fuzzy` / `-translated` を付けて保存する(「1.7」の `--blank` は `-fuzzy.po` で終わるものだけを受け付ける)
5. 用語集は `https://translate.wordpress.org/projects/{project}/ja/default/glossary/-export/` を開いて落とす(無いプロジェクトは 404。プラグインは、`{project}` の末尾を `stable` と `dev` の両方で試す)。ファイル名は `-glossary.csv` で終わるままにする

## 2. 自動化してよい範囲 / してはいけない範囲

- 自動化してよい: 差分検出、下訳生成、バリデーションスクリプトの実行、アップロード用`.po`ファイルの組み立て(1.4 の分担パイプラインもここに含まれる)
- 自動化してはいけない: 人間レビューの省略、Import操作そのものを無人で実行すること(ファイルの内容を毎回ユーザー本人が確認した上で、手動でアップロードする)
- **Importでどのステータスを選べる場合であっても**、人間レビューを経ずに即時反映してはいけない。「どうせ承認待ちだから精査しなくていい」という考え方もしない。未精査の機械翻訳を大量に投入すると、承認者の負担になり、提案が一括拒否される原因になる(ハンドブックに明記された機械翻訳の精査義務)
