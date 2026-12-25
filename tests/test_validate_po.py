#!/usr/bin/env python3
"""validate_po.py のチェック判定と CLI オプションのテスト。

対象: NUM_SPACING 系の分類と --ignore (Issue #18, #43)、ELLIPSIS (Issue #16)、
--check-terminal の TERMINAL (Issue #47)。

追加依存なし(標準ライブラリの unittest / subprocess のみ)。

    python -m unittest discover -s tests

判定ロジックは validate_po を import して直接叩き、CLI の挙動(終了コード・
サマリー)だけサブプロセスで確認する。test_cli.py は終了コードのスモーク
テスト専用なので、そちらとは分けている。

このディレクトリは開発用であり、配布物 (.skill) には含めない
(scripts/package_skill.py の EXCLUDE_DIR_NAMES と .gitattributes で除外)。
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
VALIDATE = SCRIPTS_DIR / "validate_po.py"

sys.path.insert(0, str(SCRIPTS_DIR))

import validate_po  # noqa: E402


def rule_ids(msgstr: str) -> list[str]:
    """msgstr を1エントリーとして check_number_spacing にかけ、ルールIDを返す。"""
    entry = validate_po.PoEntry(msgid="dummy", msgstr=msgstr, line=1)
    return [v.rule_id for v in validate_po.check_number_spacing(entry, Path("dummy.po"))]


class NumberSpacingClassificationTest(unittest.TestCase):
    """名前の一部になっている数字と数量の数字を切り分ける (Issue #18, #43)。

    公式スタイルガイド 1-9 の補足: バージョン番号・製品名・規格名など名前の
    一部になっている数字は、全角文字との間に半角スペースを入れる。
    スペースありは指摘せず、スペース漏れを NUM_SPACING_TOKEN で指摘する。
    """

    def test_official_examples_are_clean(self):
        """公式スタイルガイドが「正」としている表記は指摘しない。"""
        cases = [
            # 1-9 本則
            "1件のコメント。",
            "33件のエラー。",
            "%d件の投稿、%d個の文字列",
            # 1-9 の補足
            "WordPress 7.2 ベータ5",
            "PHP 8.3 以降",
            "GPLv2 のライセンス",
            # 参考: 1-9について
            "WordPress 7.1.2 リリース",
            "7.1 を起動",
            "PHP 7.4 から 8.4 まで互換性があります。",
            "ISO 8601 形式",
            "IPv6 アドレス",
            "UTF-8 を使用",
            "WordCamp Asia 2027 の参加登録",
            # 1-3
            "バージョン5.5",
        ]
        # 「スタイルガイド 1-4 の規則」も公式の正例だが、英字も小数点も無い
        # ので数量と機械的に区別できず NUM_SPACING が出る(既知の割り切り。
        # _is_token_digit の docstring を参照)。ここでは固定しない
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(rule_ids(msgstr), [])

    def test_space_after_token_digit_is_clean(self):
        """名前の一部の数字の後ろのスペースは指摘しない(以前は WARN だった)。"""
        cases = [
            "PHP 8.1 以上を必要とします。",       # 直前が半角英字 + スペース
            "PHP 8.0 より前のバージョン",
            "MainWP 5.0.2 の更新通知",
            "MainWP 101 動画ツアー",
            "ISO8601 の日時",                      # トークン内に英字
            "IPv4 の使用を強制",
            "UTC+0 のような有効な形式",
            "G2 でレビューする",
            "MainWP v6 では利用できません",        # メジャーバージョン略記
            "REST API v2 のみに対応",
            "v2 への切り替え",
            "run_updates_v1 を使用して",           # 識別子
            "list_sites_v1 を、単一サイトの",
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(rule_ids(msgstr), [])

    def test_missing_space_after_token_digit(self):
        """名前の一部の数字に全角文字が直接続いたら NUM_SPACING_TOKEN。"""
        cases = [
            "PHP 8.3以降",                         # 公式の正例からスペースを抜いた形
            "GPLv2のライセンス",
            "IPv6アドレス",
            "UTF-8を使用",
            "ISO 8601形式",
            "WordCamp Asia 2027の参加登録",
            "PHP 8.1以上が必要です。",
            "run_updates_v1を使用して",
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(rule_ids(msgstr), ["NUM_SPACING_TOKEN"])

    def test_quantity_digits_stay_num_spacing(self):
        """数量の数字の後ろのスペースは NUM_SPACING のまま(退行検知)。"""
        cases = [
            "1 件のコメント。",
            "合計 33 件のエラー。",
            "バージョン 5 へのアップグレード",     # 英字も小数点も無いので数量扱い
            "errors.length > 0 で確認して",        # トークンは 0 単体
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(rule_ids(msgstr), ["NUM_SPACING"])

    def test_version_number_after_fullwidth_word_is_not_judged(self):
        """全角語の直後のバージョン番号は、詰めても空けても指摘しない。

        公式 1-3 の例は「バージョン5.5」(詰める)、参考欄の例は「7.1 を起動」
        (空ける)で、公式の文面からどちらかに決められないため。
        """
        cases = [
            "バージョン5.5",
            "バージョン5.5に更新",
            "バージョン 6.1 には接続処理",
            "LibreSSL をバージョン 2.5.0 以上に更新",
            "ベータ5で修正",                       # 全角語の直後で詰める(公式: ベータ5)
            "UTF-8・UTF-16 に対応",                # 全角中点の前後には入れない (1-4 の例外)
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(rule_ids(msgstr), [])

    def test_numeric_placeholder_stays_num_spacing(self):
        """数値プレースホルダー直後のスペースは従来どおり NUM_SPACING。"""
        self.assertEqual(rule_ids("%d 件の投稿"), ["NUM_SPACING"])
        self.assertEqual(rule_ids("%1$d 件の投稿"), ["NUM_SPACING"])

    def test_placeholder_and_tag_letters_are_not_token_letters(self):
        """プレースホルダー・HTML タグの英字を「名前」の英字と取り違えない。"""
        cases = [
            ("%s 5件", []),                        # %s の s は名前ではない
            ("<strong>注意</strong> 5件", []),
            ("%s 5 件", ["NUM_SPACING"]),          # 数量のスペースは隠さない
            ("認証メールを %s へ送信しました。", []),  # %s は対象外 (notation-rules 6-1)
        ]
        for msgstr, expected in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(rule_ids(msgstr), expected)

    def test_both_rules_in_one_msgstr(self):
        """1つの msgstr に両方あれば、それぞれ1件ずつ報告する。

        先頭1件で打ち切ると、片方の WARN の陰にもう片方が隠れる。
        """
        ids = rule_ids("PHP 8.3以降では 1 件のエラーになります")
        self.assertEqual(sorted(ids), ["NUM_SPACING", "NUM_SPACING_TOKEN"])

    def test_same_rule_reported_once_per_msgstr(self):
        """同一ルールは msgstr ごとに1件までにまとめる。"""
        self.assertEqual(rule_ids("1 件と 2 件と 3 件"), ["NUM_SPACING"])
        self.assertEqual(rule_ids("PHP 8.1と PHP 8.2の比較"), ["NUM_SPACING_TOKEN"])

    def test_plural_msgstr_is_checked(self):
        """複数形の msgstr[N] も対象。"""
        entry = validate_po.PoEntry(
            msgid="dummy", msgstr_plural=["ISO8601の日時", "1 件のコメント"], line=1
        )
        ids = [v.rule_id for v in validate_po.check_number_spacing(entry, Path("dummy.po"))]
        self.assertEqual(sorted(ids), ["NUM_SPACING", "NUM_SPACING_TOKEN"])


def ellipsis_ids(msgstr: str) -> list[str]:
    """msgstr を1エントリーとして check_ellipsis にかけ、ルールIDを返す。"""
    entry = validate_po.PoEntry(msgid="dummy", msgstr=msgstr, line=1)
    return [v.rule_id for v in validate_po.check_ellipsis(entry, Path("dummy.po"))]


class EllipsisTest(unittest.TestCase):
    """省略記号はピリオド3個ではなく三点リーダー「…」 (Issue #16)。"""

    def test_three_dots_are_flagged(self):
        cases = [
            "読み込み中...",
            "アップロード中...",
            "しばらくお待ちください....",   # 4個以上も同じ違反
            "接続中...です",
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(ellipsis_ids(msgstr), ["ELLIPSIS"])

    def test_horizontal_ellipsis_is_ok(self):
        """リテラルの「…」(U+2026) と &hellip; は違反にしない。"""
        cases = [
            "読み込み中…",
            "読み込み中&hellip;",
            "設定を保存しました。",          # ピリオド1個
            "バージョン 1.2.3 に更新",       # 連続しないピリオド
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(ellipsis_ids(msgstr), [])

    def test_masked_contexts_are_not_flagged(self):
        """HTMLタグ・エンティティ・プレースホルダー・URL 内は対象外。"""
        cases = [
            '<a href="...">詳細</a>',
            "詳しくは https://example.com/a...b を参照",
            "%s...",                          # プレースホルダーはマスクされるが後続の ... は残る
        ]
        expected = [[], [], ["ELLIPSIS"]]
        for msgstr, want in zip(cases, expected):
            with self.subTest(msgstr=msgstr):
                self.assertEqual(ellipsis_ids(msgstr), want)

    def test_ellipsis_right_after_url_is_flagged(self):
        """URL の直後に続く省略記号は URL の一部ではないので検出する。

        URL を「空白以外の連続」でマスクすると `)...` まで飲み込んで
        見逃す。_URL_RE の過剰マッチに対する退行検知。
        """
        cases = [
            "詳しくは (https://example.com)...",
            "https://example.com/page... を参照",
            "詳しくは https://example.com をご覧ください...",
            "https://example.comを参照...",     # 空白なしで日本語が続く場合
        ]
        for msgstr in cases:
            with self.subTest(msgstr=msgstr):
                self.assertEqual(ellipsis_ids(msgstr), ["ELLIPSIS"])

    def test_plural_msgstr_is_checked(self):
        entry = validate_po.PoEntry(
            msgid="dummy", msgstr_plural=["読み込み中…", "読み込み中..."], line=1
        )
        ids = [v.rule_id for v in validate_po.check_ellipsis(entry, Path("dummy.po"))]
        self.assertEqual(ids, ["ELLIPSIS"])


SAMPLE_PO = '''msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\\n"

#: t.php:1
msgid "Requires PHP 8.1 or later."
msgstr "PHP 8.1以上を必要とします。"

#: t.php:2
msgid "1 comment"
msgstr "1 件のコメント。"
'''


class ValidateCliTest(unittest.TestCase):
    """--ignore と件数サマリーの CLI 挙動 (Issue #18)。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.po = Path(tmp.name) / "ja.po"
        self.po.write_text(SAMPLE_PO, encoding="utf-8")

    def run_validate(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(VALIDATE), str(self.po), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def test_summary_lists_each_rule(self):
        r = self.run_validate()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("NUM_SPACING_TOKEN", r.stdout)
        self.assertIn("NUM_SPACING ", r.stdout)  # サマリー行(右詰めの件数の前に空白)
        self.assertIn("合計 2 件の違反", r.stdout)

    def test_ignore_hides_rule_from_output_and_summary(self):
        r = self.run_validate("--ignore", "NUM_SPACING_TOKEN")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("NUM_SPACING_TOKEN", r.stdout)
        self.assertIn("合計 1 件の違反", r.stdout)

    def test_ignore_affects_exit_code(self):
        """--ignore で全部消えたら終了コード 0(--errors-only との違い)。"""
        r = self.run_validate("--ignore", "NUM_SPACING_TOKEN", "--ignore", "NUM_SPACING")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("違反なし", r.stdout)

    def test_ignore_accepts_comma_separated(self):
        r = self.run_validate("--ignore", "NUM_SPACING_TOKEN,NUM_SPACING")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_errors_only_does_not_change_exit_code(self):
        """--errors-only は表示を絞るだけ(既存挙動の退行検知)。"""
        r = self.run_validate("--errors-only")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn("[WARN ]", r.stdout)

    def test_unknown_rule_id_is_error(self):
        r = self.run_validate("--ignore", "NO_SUCH_RULE")
        self.assertEqual(r.returncode, 2)
        self.assertIn("不明なルールID", r.stderr)
        self.assertIn("NUM_SPACING_TOKEN", r.stderr)  # 候補一覧を出す

    def test_known_rule_ids_cover_all_emitted_rules(self):
        """チェック関数が出すルールIDが KNOWN_RULE_IDS から漏れていない。"""
        emitted = set()
        for msgstr in (
            "PHP 8.1以上", "1 件のコメント", "ワードプレスの使い方", "全角０",
            "全角Ａ", "全角！", "担当者のFacebook", "ですか?", "下さい",
        ):
            entry = validate_po.PoEntry(msgid="WordPress", msgstr=msgstr, line=1)
            for check in validate_po._CHECKS:
                emitted.update(v.rule_id for v in check(entry, Path("dummy.po")))
        self.assertLessEqual(emitted, validate_po.KNOWN_RULE_IDS)


def po_entry(msgid: str, msgstr: str) -> str:
    """単数形エントリーの .po 断片。テスト用の値は引用符・改行を含まないこと。"""
    return f'msgid "{msgid}"\nmsgstr "{msgstr}"\n\n'


TERMINAL_HEADER = 'msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'


class TerminalCheckTest(unittest.TestCase):
    """終端記号の検査は --check-terminal を付けたときだけ有効 (Issue #47)。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.po = Path(tmp.name) / "ja.po"

    def run_validate(self, body: str, *args: str) -> subprocess.CompletedProcess[str]:
        self.po.write_text(TERMINAL_HEADER + body, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(VALIDATE), str(self.po), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )

    def assert_clean(self, body: str) -> None:
        r = self.run_validate(body, "--check-terminal")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def assert_terminal(self, body: str) -> None:
        r = self.run_validate(body, "--check-terminal")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("TERMINAL", r.stdout)
        self.assertIn("合計 1 件の違反  (0 ERROR / 1 WARN)", r.stdout)

    def test_off_by_default(self):
        r = self.run_validate(po_entry("Saved.", "保存しました"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("TERMINAL", r.stdout)

    def test_on_with_option(self):
        self.assert_terminal(po_entry("Saved.", "保存しました"))
        self.assert_clean(po_entry("Saved.", "保存しました。"))

    def test_ignore_terminal(self):
        body = po_entry("Saved.", "保存しました")
        r = self.run_validate(body, "--check-terminal", "--ignore", "TERMINAL")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("TERMINAL  ", r.stdout)
        # オプションなしでも既知のルールIDとして受け付ける
        r = self.run_validate(body, "--ignore", "TERMINAL")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_errors_only_hides_terminal_warning(self):
        r = self.run_validate(po_entry("Saved.", "保存しました"), "--check-terminal", "--errors-only")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("[WARN ]", r.stdout)

    def test_untranslated_is_skipped(self):
        self.assert_clean(po_entry("Saved.", ""))

    def test_plural_is_judged_by_msgid_plural(self):
        head = 'msgid "%d item selected"\nmsgid_plural "%d items selected."\n'
        self.assert_clean(head + 'msgstr[0] "%d件の項目を選択しました。"\n')
        self.assert_terminal(head + 'msgstr[0] "%d件の項目を選択しました"\n')

    def test_hold_marker_is_stripped(self):
        self.assert_clean(po_entry("Saved.", "保存しました。 [要確認: 保存/更新]"))
        self.assert_terminal(po_entry("Saved.", "保存しました [要確認: 保存/更新]"))

    def test_trailing_tags_are_stripped(self):
        self.assert_clean(po_entry("<strong>Saved.</strong>", "<strong>保存しました。</strong>"))
        self.assert_terminal(po_entry("Saved.<br />", "保存しました<br />"))

    def test_endings_that_are_easy_to_misjudge(self):
        """ドキュメントに書いた誤検出と、指摘しない文末を固定する(判定は変えない)。"""
        clean = [
            ("Loading&hellip;", "読み込み中&hellip;"),
            ("Loading...", "読み込み中…"),
            ("See the docs (PDF)", "ドキュメント (PDF) を参照。"),  # 閉じ括弧で終わる原文は判定しない
        ]
        for msgid, msgstr in clean:
            with self.subTest(msgstr=msgstr):
                self.assert_clean(po_entry(msgid, msgstr))
        flagged = [
            ("Try again!", "もう一度お試しください。"),   # 意訳
            ("Posts, pages, etc.", "投稿や固定ページなど"),  # 略語のピリオド
        ]
        for msgid, msgstr in flagged:
            with self.subTest(msgstr=msgstr):
                self.assert_terminal(po_entry(msgid, msgstr))

    def test_terminal_is_a_known_rule_with_table_rows(self):
        """TERMINAL は _CHECKS に入らないので、既存の網羅テストでは拾えない。"""
        self.assertIn("TERMINAL", validate_po.KNOWN_RULE_IDS)
        for relpath in ("README.md", "references/contribution-workflow.md"):
            with self.subTest(relpath=relpath):
                text = (REPO_ROOT / relpath).read_text(encoding="utf-8")
                self.assertRegex(text, r"(?m)^\|\s*`TERMINAL`\s*\|\s*WARN\s*\|")


class SharedTerminalReasonTest(unittest.TestCase):
    """po_collect.py は validate_po.py の判定をそのまま使う (Issue #47)。"""

    def test_po_collect_reexports_the_same_functions(self):
        import po_collect
        for name in (
            "terminal_reason", "strip_trailing_tags", "run_len", "ellipsis_units",
            "TRAILING_TAG_RE", "TERM_RUN_RE", "HOLD_RE",
        ):
            with self.subTest(name=name):
                self.assertIs(getattr(po_collect, name), getattr(validate_po, name))

    def test_check_draft(self):
        import po_collect

        def reasons(msgid, msgstr, msgid_plural=""):
            r, notes = po_collect.check_draft(validate_po, msgid, msgstr, msgid_plural)
            return [x.split(":")[0] for x in r], [x.split(":")[0] for x in notes]

        # 末尾タグの手前で判定する
        self.assertEqual(reasons("<em>Saved.</em>", "<em>保存しました。</em>"), ([], []))
        self.assertEqual(reasons("<em>Saved.</em>", "<em>保存しました</em>"), (["TERMINAL"], []))
        # 複数形は msgid_plural で判定し、単数形との食い違いは注記だけ
        self.assertEqual(
            reasons("%d item.", "%d件の項目", "%d items"), ([], ["PLURAL_DIFF"]))
        # [要確認] はマーカーを剥がしてから check_draft に渡る(po_collect の main と同じ形)
        core = po_collect.HOLD_RE.sub("", "保存しました。 [要確認: 保存/更新]").strip()
        self.assertEqual(reasons("Saved.", core), ([], []))


class RuleTableDocsTest(unittest.TestCase):
    """ドキュメントのルール表が KNOWN_RULE_IDS と一致している (#24)。

    ルール表は README.md と references/contribution-workflow.md の2か所にある。
    ルールを足したときに片方だけ更新されてドリフトしたので、両方を実装と突き合わせる。
    表の行は「| `RULE_ID` | ERROR/WARN | ...」の形であることを前提にする。
    """

    _ROW_RE = re.compile(r"^\|\s*`([A-Z_]+)`\s*\|\s*(?:ERROR|WARN)\s*\|", re.MULTILINE)

    def _rule_ids_in(self, relpath: str) -> set[str]:
        text = (REPO_ROOT / relpath).read_text(encoding="utf-8")
        return set(self._ROW_RE.findall(text))

    def test_readme_table_matches_known_rule_ids(self):
        self.assertEqual(self._rule_ids_in("README.md"), set(validate_po.KNOWN_RULE_IDS))

    def test_workflow_table_matches_known_rule_ids(self):
        self.assertEqual(
            self._rule_ids_in("references/contribution-workflow.md"),
            set(validate_po.KNOWN_RULE_IDS),
        )


if __name__ == "__main__":
    unittest.main()
