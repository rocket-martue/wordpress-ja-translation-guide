#!/usr/bin/env python3
"""scripts/ 配下 CLI のスモークテスト。

追加依存なし(標準ライブラリの unittest / subprocess のみ)。

    python -m unittest discover -s tests

各スクリプトを import せずサブプロセスで起動し、**プロセスの終了コード**を
検査する。Issue #13 が問題にしているのは終了コードそのものであり、また
--help は argparse が SystemExit(0) を送出するため main() の戻り値では
判定できないため。

このディレクトリは開発用であり、配布物 (.skill) には含めない
(scripts/package_skill.py の EXCLUDE_DIR_NAMES と .gitattributes で除外)。

注意: update_glossary.py は実行すると外部サイトを取得し、package_skill.py は
.skill をビルドする。このテストではどちらも --help のみを実行する。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
APPLY = SCRIPTS_DIR / "apply_translations.py"

# 未翻訳エントリー2件(ヘッダーは msgid が空なので未翻訳に数えられない)
SAMPLE_PO = '''msgid ""
msgstr ""
"Project-Id-Version: test 1.0\\n"
"Content-Type: text/plain; charset=UTF-8\\n"

#: src/example.php:12
msgid "Save changes"
msgstr ""

#: src/example.php:34
msgid "Delete"
msgstr ""
'''


def run_script(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


class HelpExitCodeTest(unittest.TestCase):
    """--help / -h は終了コード 0 で終わる (Issue #13)。"""

    def test_apply_translations_help(self):
        for args in (["--help"], ["-h"]):
            with self.subTest(args=args):
                r = run_script(APPLY, *args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("PO_FILE", r.stdout)

    def test_apply_translations_help_after_positional(self):
        """PO_FILE の後ろに置いてもヘルプが出て 0 で終わる。"""
        r = run_script(APPLY, "ja.po", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PO_FILE", r.stdout)

    def test_usage_line_matches_actual_interface(self):
        """usage 行に、実際には動かない apply サブコマンドが現れない。"""
        r = run_script(APPLY, "--help")
        # usage は複数行に折り返されるため、最初の空行までをまとめて見る
        usage = r.stdout.split("\n\n")[0]
        self.assertNotIn("apply}", usage)
        self.assertIn("--list", usage)
        self.assertIn("TRANSLATIONS", usage)

    def test_sibling_scripts_help(self):
        """他のスクリプトも 0 のままであること(退行検知)。"""
        for name in (
            "validate_po.py",
            "fix_spacing.py",
            "update_glossary.py",
            "package_skill.py",
            "fetch_po.py",
        ):
            with self.subTest(script=name):
                r = run_script(SCRIPTS_DIR / name, "--help")
                self.assertEqual(r.returncode, 0, r.stderr)


class ApplyTranslationsArgsTest(unittest.TestCase):
    """apply_translations.py の引数パースの分岐。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_dir = Path(tmp.name)
        self.po = self.tmp_dir / "ja.po"
        self.po.write_text(SAMPLE_PO, encoding="utf-8")

    def test_no_args_shows_help_and_fails(self):
        r = run_script(APPLY)
        self.assertEqual(r.returncode, 2)
        self.assertIn("PO_FILE", r.stdout)

    def test_list(self):
        r = run_script(APPLY, str(self.po), "--list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("全 2 件", r.stdout)
        self.assertIn("Save changes", r.stdout)
        self.assertIn("Delete", r.stdout)

    def test_list_with_start_and_count(self):
        r = run_script(APPLY, str(self.po), "--list", "--start", "1", "--count", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Delete", r.stdout)
        self.assertNotIn("Save changes", r.stdout)

    def test_apply_inline_json(self):
        payload = json.dumps(
            {"0": {"msgid": "Save changes", "msgstr": "変更を保存"}},
            ensure_ascii=False,
        )
        r = run_script(APPLY, str(self.po), payload)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("変更を保存", self.po.read_text(encoding="utf-8"))

    def test_apply_json_file(self):
        json_path = self.tmp_dir / "translations.json"
        json_path.write_text(
            json.dumps(
                {"1": {"msgid": "Delete", "msgstr": "削除"}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        r = run_script(APPLY, str(self.po), str(json_path))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("削除", self.po.read_text(encoding="utf-8"))

    def test_list_with_translations_is_error(self):
        r = run_script(APPLY, str(self.po), "--list", "translations.json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("同時に指定できません", r.stderr)

    def test_list_after_translations_is_error(self):
        r = run_script(APPLY, str(self.po), "translations.json", "--list")
        self.assertEqual(r.returncode, 2)
        self.assertIn("同時に指定できません", r.stderr)

    def test_translations_after_start_reports_list_error(self):
        r = run_script(APPLY, str(self.po), "--start", "2", "translations.json")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--list と一緒に指定してください", r.stderr)

    def test_missing_translations_is_error(self):
        r = run_script(APPLY, str(self.po))
        self.assertEqual(r.returncode, 2)
        self.assertIn("TRANSLATIONS を指定してください", r.stderr)

    def test_start_without_list_is_error(self):
        r = run_script(APPLY, str(self.po), "translations.json", "--start", "20")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--list と一緒に指定してください", r.stderr)

    def test_start_or_count_alone_reports_list_error(self):
        """TRANSLATIONS も無い場合、TRANSLATIONS 不足ではなく --list 側を案内する。

        `ja.po --start 20` と打つ人は一覧表示を意図しているため、
        「TRANSLATIONS を指定してください」では誤誘導になる。
        """
        for args in (["--start", "20"], ["--count", "5"]):
            with self.subTest(args=args):
                r = run_script(APPLY, str(self.po), *args)
                self.assertEqual(r.returncode, 2)
                self.assertIn("--list と一緒に指定してください", r.stderr)
                self.assertNotIn("TRANSLATIONS を指定してください", r.stderr)

    def test_start_zero_without_list_is_error(self):
        """`--start 0` は既定値と同じ値だが、--list なしなら弾く。

        default=0 のままだと明示指定と未指定を区別できず、`--start 1` は
        エラーになるのに `--start 0` は素通りする、という不整合になる。
        """
        r = run_script(APPLY, str(self.po), "translations.json", "--start", "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--list と一緒に指定してください", r.stderr)

    def test_list_with_explicit_start_zero(self):
        """--list 側では `--start 0` が従来どおり通ること(上の修正の巻き添え防止)。"""
        r = run_script(APPLY, str(self.po), "--list", "--start", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Save changes", r.stdout)

    def test_non_integer_start_is_error(self):
        r = run_script(APPLY, str(self.po), "--list", "--start", "abc")
        self.assertEqual(r.returncode, 2)
        self.assertIn("整数を指定してください", r.stderr)

    def test_missing_po_file_is_error(self):
        r = run_script(APPLY, str(self.tmp_dir / "missing.po"), "--list")
        self.assertEqual(r.returncode, 2)
        self.assertIn("[ERROR]", r.stderr)


class ApplyTranslationsListPreviewTest(unittest.TestCase):
    """--list は、120 文字で切った原文に、切れた印を付ける (Issue #50)。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.po = Path(tmp.name) / "ja.po"

    def listed(self, entries: str) -> list[str]:
        self.po.write_text(SAMPLE_PO.split("\n#:")[0] + "\n" + entries, encoding="utf-8")
        r = run_script(APPLY, str(self.po), "--list")
        self.assertEqual(r.returncode, 0, r.stderr)
        return [line.strip() for line in r.stdout.splitlines() if line.strip().startswith("msgid")]

    def test_120_chars_has_no_mark(self):
        text = "a" * 120
        self.assertEqual(self.listed(f'msgid "{text}"\nmsgstr ""\n'), [f'msgid: "{text}"'])

    def test_121_chars_has_mark(self):
        self.assertEqual(
            self.listed(f'msgid "{"a" * 121}"\nmsgstr ""\n'),
            [f'msgid: "{"a" * 120}"…(全 121 文字)'])

    def test_only_long_plural_has_mark(self):
        entries = f'msgid "%d item"\nmsgid_plural "{"b" * 130}"\nmsgstr[0] ""\n'
        self.assertEqual(
            self.listed(entries),
            ['msgid: "%d item"', f'msgid_plural: "{"b" * 120}"…(全 130 文字)'])

    def test_length_is_counted_before_newline_escape(self):
        entries = f'msgid "\\n{"a" * 120}"\nmsgstr ""\n'
        self.assertEqual(self.listed(entries), [f'msgid: "\\n{"a" * 119}"…(全 121 文字)'])


BLANK_HEADER = '''msgid ""
msgstr ""
"Project-Id-Version: test 1.0\\n"
"Content-Type: text/plain; charset=UTF-8\\n"
'''

# 単数・折り返し・複数行 msgid・複数形・msgctxt・obsolete
BLANK_BODY = '''
#: src/a.php:1
msgid "Save"
msgstr "保存"

msgid ""
"A long sentence "
"on two lines."
msgstr ""
"二行に分かれた"
"長い文です。"

msgid "%d item"
msgid_plural "%d items"
msgstr[0] "%d件の項目"
msgstr[1] ""
"%d件の項目"

msgctxt "verb"
msgid "Post"
msgstr "投稿する"
msgctxt "noun"
msgid "Post"
msgstr "投稿"

#~ msgid "Old"
#~ msgstr "古い"
'''

BLANKED_BODY = '''
#: src/a.php:1
msgid "Save"
msgstr ""

msgid ""
"A long sentence "
"on two lines."
msgstr ""

msgid "%d item"
msgid_plural "%d items"
msgstr[0] ""
msgstr[1] ""

msgctxt "verb"
msgid "Post"
msgstr ""
msgctxt "noun"
msgid "Post"
msgstr ""

#~ msgid "Old"
#~ msgstr "古い"
'''


class ApplyTranslationsBlankTest(unittest.TestCase):
    """--blank は -fuzzy.po の訳を空にした写しを作る (Issue #47)。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_dir = Path(tmp.name)
        self.po = self.tmp_dir / "x-fuzzy.po"
        self.out = self.tmp_dir / "x-fuzzy-blank.po"
        self.po.write_text(BLANK_HEADER + BLANK_BODY, encoding="utf-8")

    def test_blank_copy(self):
        before = self.po.read_bytes()
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.po.read_bytes(), before)
        self.assertEqual(self.out.read_text(encoding="utf-8"), BLANK_HEADER + BLANKED_BODY)
        r = run_script(APPLY, str(self.out), "--list")
        self.assertIn("全 5 件", r.stdout)

    def test_apply_to_blank_copy(self):
        run_script(APPLY, str(self.po), "--blank")
        payload = json.dumps({"0": {"msgid": "Save", "msgstr": "保存する"}}, ensure_ascii=False)
        r = run_script(APPLY, str(self.out), payload)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('msgstr "保存する"', self.out.read_text(encoding="utf-8"))

    def test_crlf_and_bom_follow_apply(self):
        """改行と BOM は、訳の書き込み(apply)と同じ扱いになる。"""
        data = b"\xef\xbb\xbf# comment\r\n" + (BLANK_HEADER + BLANK_BODY).replace("\n", "\r\n").encode("utf-8")
        self.po.write_bytes(data)
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 0, r.stderr)
        expected = ("\ufeff# comment\n" + BLANK_HEADER + BLANKED_BODY).replace("\n", os.linesep)
        self.assertEqual(self.out.read_bytes(), expected.encode("utf-8"))

    def test_existing_output_is_not_overwritten(self):
        self.out.write_text("keep", encoding="utf-8")
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "keep")
        self.assertIn("前回の写しなら、Import が済んだのを確かめてから消してください", r.stderr)

    def test_no_entries_makes_no_copy(self):
        self.po.write_text(BLANK_HEADER, encoding="utf-8")
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("直すものがありません", r.stdout)
        self.assertFalse(self.out.exists())

    def test_no_entries_leaves_previous_copy(self):
        self.po.write_text(BLANK_HEADER, encoding="utf-8")
        self.out.write_text("keep", encoding="utf-8")
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("直すものがありません", r.stdout)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "keep")

    def test_fuzzy_flag_stops(self):
        self.po.write_text(
            BLANK_HEADER + BLANK_BODY + '\n#, php-format, fuzzy\nmsgid "%d x"\nmsgstr "%d個"\n',
            encoding="utf-8",
        )
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 2)
        self.assertIn("fuzzy", r.stderr)
        self.assertFalse(self.out.exists())

    def test_fuzzy_header_alone_is_allowed(self):
        self.po.write_text("#, fuzzy\n" + BLANK_HEADER + BLANK_BODY, encoding="utf-8")
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_mismatch_with_original_entries_stops(self):
        """msgstr の無いエントリーは写しの未翻訳一覧に出ないので、書かずに止まる。"""
        self.po.write_text(BLANK_HEADER + BLANK_BODY + '\nmsgid "No msgstr"\n', encoding="utf-8")
        r = run_script(APPLY, str(self.po), "--blank")
        self.assertEqual(r.returncode, 2)
        self.assertIn("[ERROR]", r.stderr)
        self.assertFalse(self.out.exists())

    def test_conflicting_arguments(self):
        for extra in (["--list"], ["--start", "0"], ["--count", "1"], ["t.json"]):
            with self.subTest(extra=extra):
                r = run_script(APPLY, str(self.po), "--blank", *extra)
                self.assertEqual(r.returncode, 2)
                self.assertIn("--blank", r.stderr)
                self.assertFalse(self.out.exists())

    def test_missing_po_file(self):
        r = run_script(APPLY, str(self.tmp_dir / "missing-fuzzy.po"), "--blank")
        self.assertEqual(r.returncode, 2)
        self.assertIn("ファイルが見つかりません", r.stderr)

    def test_non_fuzzy_file_name_stops(self):
        """翻訳済みの .po を渡すと正しい訳まで空になるので、-fuzzy.po 以外は受け付けない。"""
        for name in ("ja-translated.po", "ja.po"):
            with self.subTest(name=name):
                po = self.tmp_dir / name
                po.write_text(BLANK_HEADER + BLANK_BODY, encoding="utf-8")
                r = run_script(APPLY, str(po), "--blank")
                self.assertEqual(r.returncode, 2)
                self.assertIn("-fuzzy.po", r.stderr)
                self.assertFalse(po.with_name(f"{po.stem}-blank.po").exists())

    def test_fuzzy_file_name_is_case_insensitive(self):
        po = self.tmp_dir / "Y-Fuzzy.PO"
        po.write_text(BLANK_HEADER + BLANK_BODY, encoding="utf-8")
        r = run_script(APPLY, str(po), "--blank")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_next_step_hint_enables_terminal_check(self):
        run_script(APPLY, str(self.po), "--blank")
        payload = json.dumps({"0": {"msgid": "Save", "msgstr": "保存"}}, ensure_ascii=False)
        r = run_script(APPLY, str(self.out), payload)
        self.assertIn("--check-terminal", r.stdout)


if __name__ == "__main__":
    unittest.main()
