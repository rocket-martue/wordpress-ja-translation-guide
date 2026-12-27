#!/usr/bin/env python3
"""fetch_po.py のテスト。

追加依存なし(標準ライブラリのみ)。

    python -m unittest discover -s tests

外部には接続しない。テスト内で 127.0.0.1 に translate.wordpress.org を模した
サーバーを立て、fetch_po の接続先と待ち時間を差し替えて main() を呼ぶ。
git を使うテストは、利用者の git 設定を読ませず、名前とメールはテスト用の値を渡す。
git が無い環境では、そのテストだけスキップする。
"""
from __future__ import annotations

import contextlib
import html
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"

sys.path.insert(0, str(SCRIPTS_DIR))

import fetch_po  # noqa: E402

PROJECT = "wp-plugins/sample/stable"
STEM = "wp-plugins-sample-stable-ja"
README = "wp-plugins/sample/stable-readme"
OTHER = "wp-themes/sample-theme"
UNTRANSLATED = f"{STEM}-untranslated.po"
FUZZY = f"{STEM}-fuzzy.po"
TRANSLATED = f"{STEM}-translated.po"
BLANK = f"{STEM}-fuzzy-blank.po"
GLOSSARY = f"{STEM}-glossary.csv"
HAS_GIT = shutil.which("git") is not None


def remove_readonly(function, path, _error) -> None:
    """Windows では、git のオブジェクトが読み取り専用で消せないことがある。"""
    os.chmod(path, stat.S_IWRITE)
    function(path)


def q(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def entry(msgid: str, msgstr: str = "", ctxt: str | None = None, plural: str | None = None) -> str:
    lines = ["#: src/sample.php:1"]
    if ctxt is not None:
        lines.append(f'msgctxt "{q(ctxt)}"')
    lines.append(f'msgid "{q(msgid)}"')
    if plural is None:
        lines.append(f'msgstr "{q(msgstr)}"')
    else:
        lines.append(f'msgid_plural "{q(plural)}"')
        lines.append(f'msgstr[0] "{q(msgstr)}"')
    return "\n".join(lines) + "\n"


def po(*entries: str, date: str = "2026-01-01 00:00:00+0000", generator: str = "GlotPress/4.1.0") -> bytes:
    header = (
        "# Translation of Sample in Japanese\n"
        'msgid ""\n'
        'msgstr ""\n'
        f'"PO-Revision-Date: {date}\\n"\n'
        '"Content-Type: text/plain; charset=UTF-8\\n"\n'
        f'"X-Generator: {generator}\\n"\n'
        '"Language: ja_JP\\n"\n'
    )
    return "\n".join([header, *entries]).encode("utf-8")


def glossary_csv(*rows: tuple[str, str]) -> bytes:
    text = "en,ja,pos,description\n" + "".join(f"{en},{ja},noun,\n" for en, ja in rows)
    return text.encode("utf-8")


DEFAULT_UNTRANSLATED = [entry("Save changes"), entry("Delete")]
DEFAULT_FUZZY = [entry("Old text", "古い訳")]
DEFAULT_CURRENT = [entry("Cancel", "キャンセル"), entry("Close", "閉じる")]


@dataclass
class FakeProject:
    untranslated: list = field(default_factory=lambda: list(DEFAULT_UNTRANSLATED))
    fuzzy: list = field(default_factory=lambda: list(DEFAULT_FUZZY))
    current: list = field(default_factory=lambda: list(DEFAULT_CURRENT))
    waiting: list = field(default_factory=list)
    glossary: list | None = field(default_factory=lambda: [("block", "ブロック")])
    counts: dict = field(default_factory=dict)  # 件数の上書き
    broken: set = field(default_factory=set)    # 絞り込みが効かない状態名
    date: str = "2026-01-01 00:00:00+0000"

    def po(self, status: str) -> bytes:
        if status in self.broken:
            entries = self.current + self.fuzzy + self.waiting
        else:
            entries = getattr(self, status)
        return po(*entries, date=self.date)


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    filename: str | None = None
    truncated: bool = False
    retry_after: str | None = None


class FakeSite:
    def __init__(self):
        self.projects: dict[str, FakeProject] = {}
        self.overrides: dict[tuple[str, str], Response] = {}
        self.requests: list[tuple[str, str]] = []

    def respond(self, path: str) -> Response:
        parsed = urllib.parse.urlsplit(path)
        project, _, rest = parsed.path.removeprefix("/projects/").partition("/ja/default/")
        if rest == "":
            kind = "counts"
        elif rest == "export-translations/":
            kind = urllib.parse.parse_qs(parsed.query)["filters[status]"][0]
        else:
            kind = "glossary"
        self.requests.append((project, kind))
        override = self.overrides.get((project, kind))
        if isinstance(override, list):  # 順に返し、使い切ったら通常の応答
            override = override.pop(0) if override else None
        if override is not None:
            return override
        data = self.projects.get(project)
        if data is None:
            return Response(404, b"<html>not found</html>")
        base = project.replace("/", "-") + "-ja"
        if kind == "counts":
            labels = {
                "untranslated": "Untranslated", "fuzzy": "Fuzzy", "current": "Translated",
                "waiting": "Waiting", "changesrequested": "Changes requested",
            }
            links = "".join(
                f'<a href="#">{label}&nbsp;({data.counts.get(s, len(getattr(data, s, []))):,})</a>\n'
                for s, label in labels.items()
            )
            return Response(body=f"<html>{links}</html>".encode("utf-8"))
        if kind == "glossary":
            if data.glossary is None:
                return Response(404, html.escape("<no glossary>").encode("utf-8"))
            return Response(body=glossary_csv(*data.glossary), filename=f"{base}-glossary.csv")
        return Response(body=data.po(kind), filename=f"{base}.po")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        response = self.server.site.respond(self.path)
        self.send_response(response.status)
        if response.filename is not None:
            self.send_header("Content-Disposition", f'attachment; filename="{response.filename}"')
        if response.retry_after is not None:
            self.send_header("Retry-After", response.retry_after)
        length = len(response.body) + (100 if response.truncated else 0)
        self.send_header("Content-Length", str(length))
        self.end_headers()
        self.wfile.write(response.body)
        self.close_connection = True

    def log_message(self, *args):
        pass


class FetchTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        # 空白と日本語を含むパスでも動くことを、全部のテストで通す
        self.dir = self.root / "翻訳 フォルダ"

        self.site = FakeSite()
        self.site.projects[PROJECT] = FakeProject()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.site = self.site
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        env = {
            "no_proxy": "127.0.0.1",
            "NO_PROXY": "127.0.0.1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CEILING_DIRECTORIES": str(self.root.parent),
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
            os.environ.pop(name, None)

        for name, value in (
            ("BASE_URL", f"http://127.0.0.1:{server.server_port}/projects"),
            ("WAIT_SECONDS", 0),
        ):
            attr = mock.patch.object(fetch_po, name, value)
            attr.start()
            self.addCleanup(attr.stop)

        # 429 のやり直しの待ちは、実際には待たずに秒数を記録する
        self.waits: list[float] = []
        waiter = mock.patch.object(fetch_po, "pause", self.waits.append)
        waiter.start()
        self.addCleanup(waiter.stop)

    # --- 実行と確認 ---

    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = fetch_po.main(list(args))
            except SystemExit as error:
                code = error.code
        return code, out.getvalue()

    def fetch(self, *extra: str, projects: tuple[str, ...] = (PROJECT,)) -> tuple[int, str]:
        return self.run_main(*projects, "--dir", str(self.dir), *extra)

    def fetch_ok(self, *extra: str, projects: tuple[str, ...] = (PROJECT,)) -> str:
        code, out = self.fetch(*extra, projects=projects)
        self.assertEqual(code, 0, out)
        return out

    def snapshot(self) -> dict[str, bytes | None]:
        result: dict[str, bytes | None] = {}
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root)
            if ".git" in rel.parts:
                continue
            result[rel.as_posix()] = None if path.is_dir() else path.read_bytes()
        return result

    def assert_untouched(self, code_expected: int, *extra: str, projects: tuple[str, ...] = (PROJECT,)) -> str:
        before = self.snapshot()
        code, out = self.fetch(*extra, projects=projects)
        self.assertEqual(code, code_expected, out)
        self.assertEqual(self.snapshot(), before, out)
        return out

    def local(self, name: str, body: bytes) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        path.write_bytes(body)
        return path

    # --- git ---

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.dir, check=True, capture_output=True)

    def init_git(self) -> None:
        if not HAS_GIT:
            self.skipTest("git が無い")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q")

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "test")

    def change_site(self) -> None:
        """未翻訳・fuzzy・翻訳済み・用語集がすべて変わる更新を、サイト側に入れる。"""
        data = self.site.projects[PROJECT]
        data.untranslated = data.untranslated + [entry("New string")]
        data.fuzzy = data.fuzzy + [entry("Another old", "別の古い訳")]
        data.current = data.current + [entry("Open", "開く")]
        data.glossary = data.glossary + [("theme", "テーマ")]


class NormalTest(FetchTestCase):
    def test_saves_three_states_and_glossary(self):
        out = self.fetch_ok()
        data = self.site.projects[PROJECT]
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()),
            sorted([UNTRANSLATED, FUZZY, TRANSLATED, GLOSSARY]),
        )
        self.assertEqual((self.dir / UNTRANSLATED).read_bytes(), data.po("untranslated"))
        self.assertEqual((self.dir / FUZZY).read_bytes(), data.po("fuzzy"))
        self.assertEqual((self.dir / TRANSLATED).read_bytes(), data.po("current"))
        self.assertEqual((self.dir / GLOSSARY).read_bytes(), glossary_csv(*data.glossary))
        self.assertIn("新規", out)
        self.assertNotIn((PROJECT, "waiting"), self.site.requests)

    def test_project_without_glossary(self):
        self.site.projects[PROJECT].glossary = None
        self.fetch_ok()
        self.assertFalse((self.dir / GLOSSARY).exists())

    def test_keeps_local_glossary_and_reports_when_site_has_none(self):
        self.site.projects[PROJECT].glossary = None
        path = self.local(GLOSSARY, glossary_csv(("block", "ブロック")))
        out = self.fetch_ok()
        self.assertEqual(path.read_bytes(), glossary_csv(("block", "ブロック")))
        self.assertIn(GLOSSARY, out)

    def test_readme_project_does_not_fetch_glossary(self):
        self.site.projects[README] = FakeProject()
        self.fetch_ok(projects=(PROJECT, README))
        self.assertNotIn((README, "glossary"), self.site.requests)
        self.assertEqual(len(list(self.dir.iterdir())), 7)

    def test_empty_state_is_saved(self):
        self.site.projects[PROJECT].fuzzy = []
        self.fetch_ok()
        self.assertEqual((self.dir / FUZZY).read_bytes(), po(date="2026-01-01 00:00:00+0000"))

    def test_duplicate_projects_are_fetched_once(self):
        self.fetch_ok(projects=(PROJECT, PROJECT + "/"))
        self.assertEqual(self.site.requests.count((PROJECT, "counts")), 1)

    def test_counts_writes_nothing(self):
        self.site.projects[PROJECT].counts = {"waiting": 1234}
        before = self.snapshot()
        code, out = self.run_main(PROJECT, "--counts")
        self.assertEqual(code, 0, out)
        self.assertIn("1234", out)
        self.assertIn("Untranslated 2", out)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.site.requests, [(PROJECT, "counts")])

    def test_counts_with_dir_writes_nothing(self):
        self.fetch_ok("--counts")
        self.assertFalse(self.dir.exists())


class ArgumentTest(FetchTestCase):
    def test_dir_is_required(self):
        code, out = self.run_main(PROJECT)
        self.assertEqual(code, 2, out)

    def test_bad_project_names(self):
        for name in ("sample", "Wp-plugins/sample", "wp-plugins/../x", "./x", "wp-plugins//x",
                     "wp-plugins/a b", "https://example.com/x"):
            with self.subTest(name=name):
                code, out = self.run_main(name, "--dir", str(self.dir))
                self.assertEqual(code, 2, out)
        self.assertEqual(self.site.requests, [])

    def test_force_requires_reason(self):
        code, out = self.fetch("--force")
        self.assertEqual(code, 2, out)

    def test_force_before_project_is_an_argument_error(self):
        """--force の直後にプロジェクト名を書くと、理由とみなされて引数の間違いになる。"""
        code, out = self.run_main("--dir", str(self.dir), "--force", "unsaved", PROJECT)
        self.assertEqual(code, 2, out)
        self.assertEqual(self.site.requests, [])


class FailureTest(FetchTestCase):
    """取得と確認の失敗は終了コード 1 で、手元は何も変わらない。"""

    def setUp(self):
        super().setUp()
        self.local(UNTRANSLATED, po(entry("Save changes", "手元の訳")))
        self.local("memo.txt", b"memo")

    def check(self, *extra: str, projects: tuple[str, ...] = (PROJECT,)) -> str:
        out = self.assert_untouched(1, *extra, projects=projects)
        self.assertIn("失敗", out)
        return out

    def test_404(self):
        out = self.check(projects=("wp-plugins/nothing/stable",))
        self.assertIn("/projects/wp-plugins/nothing/stable/ja/default/", out)
        self.assertIn("contribution-workflow.md", out)

    def test_500(self):
        self.site.overrides[(PROJECT, "fuzzy")] = Response(500, b"error")
        self.check()

    def test_cannot_connect(self):
        with mock.patch.object(fetch_po, "BASE_URL", "http://127.0.0.1:1/projects"):
            out = self.check()
        self.assertIn("http://127.0.0.1:1/projects/wp-plugins/sample/stable/ja/default/", out)

    def test_truncated_response(self):
        self.site.overrides[(PROJECT, "current")] = Response(
            body=po(*DEFAULT_CURRENT), filename=f"{STEM}.po", truncated=True)
        self.check()

    def test_html_with_200(self):
        for kind, filename in (
            ("untranslated", f"{STEM}.po"),
            ("fuzzy", None),
            ("glossary", f"{STEM}-glossary.csv"),
        ):
            with self.subTest(kind=kind):
                self.site.overrides = {(PROJECT, kind): Response(body=b"<html>msgid</html>", filename=filename)}
                self.check()

    def test_not_utf8(self):
        self.site.overrides[(PROJECT, "current")] = Response(
            body=po(*DEFAULT_CURRENT) + b'\nmsgid "a"\nmsgstr "\xff"\n', filename=f"{STEM}.po")
        self.check()

    def test_untranslated_filter_ignored(self):
        self.site.projects[PROJECT].broken = {"untranslated"}
        self.check()

    def test_current_filter_ignored(self):
        self.site.projects[PROJECT].broken = {"current"}
        self.check()

    def test_fuzzy_filter_ignored(self):
        self.site.projects[PROJECT].broken = {"fuzzy"}
        self.check()

    def test_all_filters_ignored(self):
        self.site.projects[PROJECT].broken = {"untranslated", "fuzzy", "current"}
        self.check()

    def test_large_count_gap(self):
        for counts in ({"untranslated": 8}, {"current": 200}):
            with self.subTest(counts=counts):
                self.site.projects[PROJECT].counts = counts
                self.check()

    def test_counts_unreadable(self):
        self.site.overrides[(PROJECT, "counts")] = Response(body=b"<html>no counts</html>")
        self.check()
        code, out = self.run_main(PROJECT, "--counts")
        self.assertEqual(code, 1, out)

    def test_bad_filename(self):
        for filename in (None, "../evil-ja.po", "sample.po", "a b-ja.po", f"{STEM}.php"):
            with self.subTest(filename=filename):
                self.site.overrides[(PROJECT, "untranslated")] = Response(
                    body=po(*DEFAULT_UNTRANSLATED), filename=filename)
                self.check()

    def test_bad_glossary_filename(self):
        self.site.overrides[(PROJECT, "glossary")] = Response(
            body=glossary_csv(("a", "b")), filename="glossary.csv")
        self.check()

    def test_same_save_name_from_two_projects(self):
        self.site.projects[OTHER] = FakeProject(glossary=None)
        for status, entries in (("untranslated", DEFAULT_UNTRANSLATED), ("fuzzy", DEFAULT_FUZZY),
                                ("current", DEFAULT_CURRENT)):
            self.site.overrides[(OTHER, status)] = Response(body=po(*entries), filename=f"{STEM}.po")
        self.check(projects=(PROJECT, OTHER))

    def test_second_project_fails(self):
        self.check(projects=(PROJECT, "wp-themes/nothing"))

    def test_new_dir_is_not_created(self):
        shutil.rmtree(self.dir)
        self.check(projects=("wp-themes/nothing",))

    def test_waiting_cannot_be_checked(self):
        """Import し忘れの疑いを確かめる waiting が取れない・おかしいときは失敗。"""
        for response in (
            Response(500, b"error"),
            Response(body=b"<html></html>", filename=f"{STEM}.po"),
            Response(body=po(entry("Save changes")), filename=f"{STEM}.po"),
        ):
            with self.subTest(body=response.body[:20]):
                self.site.overrides[(PROJECT, "waiting")] = response
                self.check("--force", "unsaved")


class UnsavedStopTest(FetchTestCase):
    """git で元に戻せないファイルは、上書きしない。"""

    def seed(self) -> None:
        self.fetch_ok()
        self.change_site()

    def check_stop(self) -> str:
        out = self.assert_untouched(3)
        self.assertIn("unsaved", out)
        self.assertIn("停止", out)
        return out

    def test_uncommitted(self):
        self.init_git()
        self.seed_committed_then_edit()
        out = self.check_stop()
        self.assertIn(TRANSLATED, out)

    def seed_committed_then_edit(self) -> None:
        self.fetch_ok()
        self.commit()
        self.change_site()
        with (self.dir / TRANSLATED).open("ab") as f:
            f.write(b"\n# local note\n")

    def test_staged_only(self):
        self.init_git()
        self.seed_committed_then_edit()
        self.git("add", "-A")
        self.check_stop()

    def test_untracked(self):
        self.init_git()
        self.seed()
        self.check_stop()

    def test_ignored(self):
        self.init_git()
        (self.dir / ".gitignore").write_text("*.po\n*.csv\n", encoding="utf-8")
        self.commit()
        self.seed()
        self.check_stop()

    def test_assume_unchanged(self):
        self.init_git()
        self.fetch_ok()
        self.commit()
        self.git("update-index", "--assume-unchanged", TRANSLATED)
        self.change_site()
        self.check_stop()

    def test_outside_git_with_local_only_translation(self):
        self.seed()
        self.local(TRANSLATED, po(*DEFAULT_CURRENT, entry("Mine", "手元だけ")))
        out = self.check_stop()
        self.assertIn("--dir", out)

    def test_without_git_command(self):
        self.seed()
        self.local(TRANSLATED, po(*DEFAULT_CURRENT, entry("Mine", "手元だけ")))
        with mock.patch.object(fetch_po, "GIT", "git-command-that-does-not-exist"):
            self.check_stop()

    def test_git_error(self):
        self.seed()
        self.local(TRANSLATED, po(*DEFAULT_CURRENT, entry("Mine", "手元だけ")))
        (self.dir / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
        self.check_stop()

    def test_outside_git_unreadable_local_file(self):
        self.seed()
        self.local(TRANSLATED, "msgid".encode("utf-16"))
        self.check_stop()

    def test_force_unsaved(self):
        self.init_git()
        self.seed()
        out = self.fetch_ok("--force", "unsaved")
        self.assertIn("更新", out)
        self.assertEqual((self.dir / TRANSLATED).read_bytes(), self.site.projects[PROJECT].po("current"))


class UnimportedStopTest(FetchTestCase):
    """手元で訳してあるのに、サイトに残っているときは上書きしない。"""

    def commit_local(self) -> None:
        if HAS_GIT:
            self.commit()

    def seed(self, name: str, *entries: str) -> None:
        """取得してコミットし、手元の 1 ファイルを訳した状態でコミットする。"""
        self.init_git()
        self.fetch_ok()
        self.local(name, po(*entries))
        self.commit()

    def check_stop(self, name: str) -> str:
        out = self.assert_untouched(3)
        self.assertIn("unimported", out)
        self.assertIn(name, out)
        self.assertIn((PROJECT, "waiting"), self.site.requests)
        return out

    def test_committed_untranslated_not_imported(self):
        self.seed(UNTRANSLATED, entry("Save changes", "変更を保存"), entry("Delete"))
        out = self.check_stop(UNTRANSLATED)
        self.assertIn("1 件", out)
        self.assertIn("Save changes", out)
        self.assertIn("却下", out)
        self.assertIn("理由を確かめる", out)

    def test_fuzzy_not_imported(self):
        self.seed(FUZZY, entry("Old text", "新しい訳"))
        out = self.check_stop(FUZZY)
        self.assertIn("ほかの人", out)

    def test_blank_not_imported_even_if_same_translation(self):
        """古い訳をそのまま採用した写しも、サイトに残っていれば止まる。"""
        self.seed(BLANK, entry("Old text", "古い訳"))
        self.change_site()
        self.check_stop(BLANK)

    def test_blank_is_not_checked_when_fuzzy_is_unchanged(self):
        self.seed(BLANK, entry("Old text", "直した訳"))
        out = self.fetch_ok()
        self.assertIn("変更なし", out)

    def test_blank_is_not_touched_and_reported(self):
        self.seed(BLANK, entry("Old text", "直した訳"))
        data = self.site.projects[PROJECT]
        data.fuzzy = [entry("Another old", "別の古い訳")]
        data.current = data.current + [entry("Old text", "直した訳")]
        before = (self.dir / BLANK).read_bytes()
        out = self.fetch_ok()
        self.assertEqual((self.dir / BLANK).read_bytes(), before)
        self.assertIn(BLANK, out)

    def test_msgctxt_is_distinguished(self):
        data = self.site.projects[PROJECT]
        data.untranslated = [entry("Name", ctxt="link"), entry("Name", ctxt="user")]
        self.seed(UNTRANSLATED, entry("Name", "名称", ctxt="link"), entry("Name", ctxt="user"))
        out = self.check_stop(UNTRANSLATED)
        self.assertIn("1 件", out)

    def test_msgctxt_imported_one_does_not_stop(self):
        data = self.site.projects[PROJECT]
        data.untranslated = [entry("Name", ctxt="link"), entry("Name", ctxt="user")]
        self.seed(UNTRANSLATED, entry("Name", "名称", ctxt="link"), entry("Name", ctxt="user"))
        data.untranslated = [entry("Name", ctxt="user")]
        data.current = data.current + [entry("Name", "名称", ctxt="link")]
        self.fetch_ok()

    def test_plural_not_imported(self):
        data = self.site.projects[PROJECT]
        data.untranslated = [entry("%d item", plural="%d items")]
        self.seed(UNTRANSLATED, entry("%d item", "%d件", plural="%d items"))
        self.check_stop(UNTRANSLATED)

    def test_waiting_with_same_translation_does_not_stop(self):
        data = self.site.projects[PROJECT]
        self.seed(FUZZY, entry("Old text", "新しい訳"))
        data.waiting = [entry("Old text", "新しい訳")]
        out = self.fetch_ok()
        self.assertIn((PROJECT, "waiting"), self.site.requests)
        self.assertNotIn("unimported", out)
        self.assertFalse(any("waiting" in p.name for p in self.dir.iterdir()))

    def test_waiting_with_same_translation_for_blank(self):
        self.seed(BLANK, entry("Old text", "古い訳"))
        self.change_site()
        self.site.projects[PROJECT].waiting = [entry("Old text", "古い訳")]
        self.fetch_ok()

    def test_waiting_with_other_translation_stops(self):
        self.seed(UNTRANSLATED, entry("Save changes", "変更を保存"))
        self.site.projects[PROJECT].waiting = [entry("Save changes", "別の人の訳")]
        self.check_stop(UNTRANSLATED)

    def test_multiple_waiting_including_own(self):
        self.seed(UNTRANSLATED, entry("Save changes", "変更を保存"))
        self.site.projects[PROJECT].untranslated = [entry("Delete")]
        self.site.projects[PROJECT].fuzzy = [entry("Save changes", "古い訳")]
        self.site.projects[PROJECT].waiting = [
            entry("Save changes", "別の人の訳"), entry("Save changes", "変更を保存")]
        self.fetch_ok()

    def test_force_unimported(self):
        self.seed(UNTRANSLATED, entry("Save changes", "変更を保存"))
        out = self.fetch_ok("--force", "unimported")
        self.assertEqual((self.dir / UNTRANSLATED).read_bytes(), po(*DEFAULT_UNTRANSLATED))
        self.assertIn("unimported", out)


class AlreadyTranslatedTest(FetchTestCase):
    """手元の訳と同じ訳がサイトの翻訳済みにあれば、Import し忘れではない。"""

    def seed(self, name: str) -> None:
        self.init_git()
        self.fetch_ok()
        self.local(name, po(entry("Old text", "直した訳")))
        self.commit()
        data = self.site.projects[PROJECT]
        data.current = data.current + [entry("Old text", "直した訳")]
        data.fuzzy = data.fuzzy + [entry("Another old", "別の古い訳")]

    def test_same_translation_on_translated_does_not_stop(self):
        for name in (FUZZY, BLANK):
            with self.subTest(name=name):
                if self.dir.exists():
                    shutil.rmtree(self.dir, onerror=remove_readonly)
                self.site.projects[PROJECT] = FakeProject()
                self.site.requests.clear()
                self.seed(name)
                self.fetch_ok()
                self.assertNotIn((PROJECT, "waiting"), self.site.requests)


class WriteRootTest(FetchTestCase):
    def test_missing_root_ends_with_write_error(self):
        """存在しないドライブのように、ルートまで無いときも終わる。"""
        blocker = self.root / "a file"
        blocker.write_bytes(b"x")
        calls = []

        def exists(path, *args, **kwargs):
            calls.append(path)
            if len(calls) > 200:  # 終わらないときに、メモリを使い続けない
                raise AssertionError("親をたどるのが終わらない")
            return False

        with mock.patch.object(Path, "exists", exists):
            with self.assertRaises(fetch_po.WriteError):
                fetch_po.write_files(blocker / "sub", [(blocker / "sub" / "a.po", b"")])


class LocalTermsStopTest(FetchTestCase):
    def seed(self) -> None:
        self.init_git()
        self.fetch_ok()
        self.local(GLOSSARY, glossary_csv(("block", "ブロック"), ("pattern", "パターン")))
        self.commit()

    def test_local_only_term_stops(self):
        self.seed()
        out = self.assert_untouched(3)
        self.assertIn("local-terms", out)
        self.assertIn("pattern", out)

    def test_translation_difference_only_does_not_stop(self):
        self.seed()
        self.local(GLOSSARY, glossary_csv(("Block", "別の訳")))
        self.commit()
        self.fetch_ok()

    def test_force_passes_only_named_reasons(self):
        self.seed()
        self.local(UNTRANSLATED, po(entry("Save changes", "変更を保存")))
        # 未コミット(unsaved)・Import し忘れ(unimported)・手元だけの語(local-terms)の 3 つが当たる
        out = self.assert_untouched(3, "--force", "local-terms")
        self.assertIn("unimported", out)
        self.assert_untouched(3, "--force", "unsaved", "unimported")
        self.assert_untouched(3, "--force", "unsaved", "--force", "local-terms")
        self.fetch_ok("--force", "unsaved", "unimported", "local-terms")


class NoStopTest(FetchTestCase):
    def test_committed_files_are_updated(self):
        self.init_git()
        self.fetch_ok()
        self.commit()
        self.change_site()
        out = self.fetch_ok()
        self.assertIn("更新", out)
        self.assertEqual((self.dir / FUZZY).read_bytes(), self.site.projects[PROJECT].po("fuzzy"))

    def test_dir_inside_another_repository(self):
        """--dir が、上の階層にあるリポジトリの中でも、コミット済みなら更新できる。"""
        if not HAS_GIT:
            self.skipTest("git が無い")
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True, capture_output=True)
        self.fetch_ok()
        self.commit()
        self.change_site()
        self.fetch_ok()

    def test_same_content_ends_without_change(self):
        """未追跡のままでも、中身が同じなら止まらない。"""
        self.fetch_ok()
        before = self.snapshot()
        out = self.fetch_ok()
        self.assertIn("変更なし", out)
        self.assertNotIn("更新", out)
        self.assertEqual(self.snapshot(), before)

    def test_only_header_date_and_line_endings_differ(self):
        if HAS_GIT:
            self.init_git()
        self.fetch_ok()
        path = self.dir / TRANSLATED
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.site.projects[PROJECT].date = "2026-02-02 00:00:00+0000"
        before = self.snapshot()
        out = self.fetch_ok()
        self.assertNotIn("更新", out)
        self.assertEqual(self.snapshot(), before)

    def test_outside_git_without_local_only_translation(self):
        self.fetch_ok()
        self.change_site()
        self.fetch_ok()
        self.assertEqual((self.dir / TRANSLATED).read_bytes(), self.site.projects[PROJECT].po("current"))

    def test_small_count_gap(self):
        self.site.projects[PROJECT].counts = {"untranslated": 7, "current": 1}
        out = self.fetch_ok()
        self.assertIn("注意", out)

    def test_count_gap_within_five_percent(self):
        data = self.site.projects[PROJECT]
        data.current = [entry(f"String {i}", "訳") for i in range(190)]
        data.counts = {"current": 200}
        self.fetch_ok()


class EntryOrderTest(FetchTestCase):
    """サイトは、取るたびにエントリーの順番が変わることがある。"""

    def reorder_site(self) -> None:
        data = self.site.projects[PROJECT]
        data.untranslated = list(reversed(data.untranslated))
        data.current = list(reversed(data.current))

    def test_order_only_difference_is_not_a_change(self):
        self.fetch_ok()
        self.reorder_site()
        before = self.snapshot()
        out = self.fetch_ok()
        self.assertNotIn("更新", out)
        self.assertEqual(self.snapshot(), before)

    def test_order_only_difference_with_crlf(self):
        self.fetch_ok()
        path = self.dir / TRANSLATED
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.reorder_site()
        out = self.fetch_ok()
        self.assertNotIn("更新", out)

    def test_number_of_same_blocks_is_distinguished(self):
        self.fetch_ok()
        self.local(TRANSLATED, po(*DEFAULT_CURRENT, DEFAULT_CURRENT[0]))
        out = self.fetch_ok()
        self.assertIn(f"更新\t2 件\t{TRANSLATED}", out)


class OutsideGitWaitingTest(FetchTestCase):
    """git で確かめられないとき、waiting にある訳は「サイトに無い訳」にしない。"""

    def seed(self) -> None:
        self.fetch_ok()
        self.local(TRANSLATED, po(*DEFAULT_CURRENT, entry("Mine", "送った訳")))
        self.change_site()

    def test_translation_in_waiting_does_not_stop(self):
        self.seed()
        self.site.projects[PROJECT].waiting = [entry("Mine", "送った訳")]
        self.fetch_ok()
        self.assertEqual(self.site.requests.count((PROJECT, "waiting")), 1)

    def test_other_translation_in_waiting_stops(self):
        self.seed()
        self.site.projects[PROJECT].waiting = [entry("Mine", "別の訳")]
        out = self.assert_untouched(3)
        self.assertIn("unsaved", out)

    def test_waiting_is_fetched_once_for_both_checks(self):
        self.seed()
        self.local(UNTRANSLATED, po(entry("Save changes", "変更を保存")))
        self.site.projects[PROJECT].waiting = [
            entry("Mine", "送った訳"), entry("Save changes", "変更を保存")]
        self.fetch_ok()
        self.assertEqual(self.site.requests.count((PROJECT, "waiting")), 1)

    def test_waiting_failure(self):
        self.seed()
        self.site.overrides[(PROJECT, "waiting")] = Response(500, b"error")
        out = self.assert_untouched(1)
        self.assertIn("失敗", out)

    def test_waiting_is_not_fetched_without_suspects(self):
        self.fetch_ok()
        self.change_site()
        self.fetch_ok()
        self.assertNotIn((PROJECT, "waiting"), self.site.requests)


class OutsideGitGlossaryTest(FetchTestCase):
    """git で確かめられないとき、用語集の手元で直した行は失わない。"""

    def seed(self, row: tuple[str, str]) -> None:
        self.fetch_ok()
        self.local(GLOSSARY, glossary_csv(row))

    def test_edited_translation_stops(self):
        self.seed(("block", "手元で直した訳"))
        out = self.assert_untouched(3)
        self.assertIn("[unsaved]", out)
        self.assertIn(GLOSSARY, out)
        self.fetch_ok("--force", "unsaved")

    def test_edited_description_stops(self):
        self.fetch_ok()
        self.local(GLOSSARY, "en,ja,pos,description\nblock,ブロック,noun,手元のメモ\n".encode("utf-8"))
        self.assertIn("[unsaved]", self.assert_untouched(3))

    def test_rows_that_are_all_on_site_do_not_stop(self):
        self.fetch_ok()
        self.change_site()
        self.fetch_ok()

    def test_unreadable_glossary_stops(self):
        self.fetch_ok()
        self.local(GLOSSARY, "en,ja\n".encode("utf-16"))
        self.assertIn("[unsaved]", self.assert_untouched(3))


class WaitingFilterTest(FetchTestCase):
    """waiting の絞り込みが効いていないときは、除外に使わずに失敗にする。"""

    def setUp(self):
        super().setUp()
        self.fetch_ok()
        self.local(UNTRANSLATED, po(entry("Save changes", "変更を保存")))

    def test_waiting_filter_ignored(self):
        self.site.projects[PROJECT].broken = {"waiting"}
        out = self.assert_untouched(1)
        self.assertIn("絞り込み", out)

    def test_half_of_current_in_waiting(self):
        self.site.projects[PROJECT].waiting = [DEFAULT_CURRENT[0]]
        self.site.projects[PROJECT].counts = {"waiting": 0}
        out = self.assert_untouched(1)
        self.assertIn("絞り込み", out)

    def test_small_overlap_with_exact_count_passes(self):
        self.site.projects[PROJECT].waiting = [DEFAULT_CURRENT[0], entry("Save changes", "変更を保存")]
        self.fetch_ok()

    def test_three_overlaps_fail_even_with_exact_count(self):
        data = self.site.projects[PROJECT]
        data.current = data.current + [entry("Open", "開く")]
        data.waiting = list(data.current)
        out = self.assert_untouched(1)
        self.assertIn("絞り込み", out)

    def test_unreadable_waiting_count_fails(self):
        links = "".join(f"<a>{label} ({n})</a>" for label, n in (
            ("Untranslated", 2), ("Fuzzy", 1), ("Translated", 2)))
        self.site.overrides[(PROJECT, "counts")] = Response(body=links.encode("utf-8"))
        self.site.projects[PROJECT].waiting = [DEFAULT_CURRENT[0]]
        out = self.assert_untouched(1)
        self.assertIn("絞り込み", out)

    def test_other_translations_of_current_are_normal(self):
        self.site.projects[PROJECT].waiting = [
            entry("Cancel", "中止"), entry("Close", "終了"), entry("Save changes", "変更を保存")]
        self.fetch_ok()

    def test_not_checked_without_current(self):
        (self.dir / TRANSLATED).unlink()  # 手元の翻訳済みは、サイトに無い訳になるので置かない
        self.site.projects[PROJECT].current = []
        self.site.projects[PROJECT].waiting = [entry("Save changes", "変更を保存")]
        self.fetch_ok()


class TooManyRequestsTest(FetchTestCase):
    def refuse(self, kind: str, *retry_after: str | None) -> None:
        """kind の応答を、指定した回数だけ 429 にする。"""
        self.site.overrides = {
            (PROJECT, kind): [Response(429, b"slow down", retry_after=value) for value in retry_after]}
        self.site.requests.clear()
        self.waits.clear()

    def test_retries_and_succeeds(self):
        for kind in ("counts", "fuzzy", "glossary"):
            with self.subTest(kind=kind):
                self.refuse(kind, None)
                out = self.fetch_ok()
                self.assertIn("アクセスが多すぎるため断られた。30 秒待ってやり直す", out)
                self.assertEqual(self.waits, [30])
                self.assertEqual(self.site.requests.count((PROJECT, kind)), 2)

    def test_gives_up_after_two_retries(self):
        for kind in ("counts", "fuzzy", "glossary"):
            with self.subTest(kind=kind):
                self.refuse(kind, None, None, None, None)
                out = self.assert_untouched(1)
                self.assertIn("HTTP 429", out)
                self.assertIn("時間をおいて", out)
                self.assertEqual(self.waits, [30, 30])
                self.assertEqual(self.site.requests.count((PROJECT, kind)), 3)

    def test_retry_after_seconds_are_used(self):
        self.refuse("fuzzy", "5", "60")
        self.fetch_ok()
        self.assertEqual(self.waits, [5, 60])

    def test_long_retry_after_is_not_waited(self):
        self.refuse("fuzzy", "61")
        out = self.assert_untouched(1)
        self.assertIn("61 秒", out)
        self.assertEqual(self.waits, [])
        self.assertEqual(self.site.requests.count((PROJECT, "fuzzy")), 1)

    def test_unusable_retry_after_means_default(self):
        for value in ("Wed, 21 Oct 2026 07:28:00 GMT", "soon", "-5", "1.5", ""):
            with self.subTest(value=value):
                self.refuse("fuzzy", value)
                self.fetch_ok()
                self.assertEqual(self.waits, [30])

    def test_other_errors_are_not_retried(self):
        self.site.overrides[(PROJECT, "fuzzy")] = Response(500, b"error", retry_after="1")
        self.assert_untouched(1)
        self.assertEqual(self.waits, [])
        self.assertEqual(self.site.requests.count((PROJECT, "fuzzy")), 1)


DEV = "wp-plugins/sample/dev"
DEV_GLOSSARY = "wp-plugins-sample-dev-ja-glossary.csv"


class GlossaryFallbackTest(FetchTestCase):
    """プラグインの用語集は、stable と dev のどちらにあるか決まっていない。"""

    def setUp(self):
        super().setUp()
        self.site.projects[DEV] = FakeProject()

    def only(self, project: str) -> None:
        for name in (PROJECT, DEV):
            if name != project:
                self.site.projects[name].glossary = None

    def csv_names(self) -> list[str]:
        return sorted(p.name for p in self.dir.glob("*.csv"))

    def test_stable_takes_dev_glossary(self):
        self.only(DEV)
        out = self.fetch_ok()
        self.assertEqual(self.csv_names(), [DEV_GLOSSARY])
        self.assertIn(f"用語集は {DEV} から取った", out)

    def test_dev_takes_stable_glossary(self):
        self.only(PROJECT)
        out = self.fetch_ok(projects=(DEV,))
        self.assertEqual(self.csv_names(), [GLOSSARY])
        self.assertIn(f"用語集は {PROJECT} から取った", out)

    def test_own_glossary_comes_first(self):
        out = self.fetch_ok()
        self.assertEqual(self.csv_names(), [GLOSSARY])
        self.assertNotIn((DEV, "glossary"), self.site.requests)
        self.assertNotIn("から取った", out)

    def test_none_on_both_sides(self):
        self.only("")
        out = self.fetch_ok()
        self.assertEqual(self.csv_names(), [])
        self.assertIn((DEV, "glossary"), self.site.requests)
        self.assertIn("用語集は無い", out)

    def test_failure_on_the_other_side(self):
        self.only(DEV)
        self.site.overrides[(DEV, "glossary")] = Response(500, b"error")
        self.assert_untouched(1)

    def test_both_projects_share_one_glossary(self):
        for source in (DEV, PROJECT):
            for projects in ((PROJECT, DEV), (DEV, PROJECT)):
                with self.subTest(source=source, projects=projects):
                    shutil.rmtree(self.dir, ignore_errors=True)
                    self.site.projects = {PROJECT: FakeProject(), DEV: FakeProject()}
                    self.only(source)
                    self.site.requests.clear()
                    out = self.fetch_ok(projects=projects)
                    name = DEV_GLOSSARY if source == DEV else GLOSSARY
                    self.assertEqual(self.csv_names(), [name])
                    self.assertEqual(self.site.requests.count((source, "glossary")), 1)
                    self.assertEqual(out.count(f"件\t{name}"), 1)
                    self.assertNotIn("用語集は無い", out)

    def test_both_projects_and_both_glossaries(self):
        self.fetch_ok(projects=(PROJECT, DEV))
        self.assertEqual(self.csv_names(), sorted([GLOSSARY, DEV_GLOSSARY]))

    def test_shared_glossary_is_checked_once(self):
        self.only(DEV)
        self.fetch_ok(projects=(PROJECT, DEV))
        self.local(DEV_GLOSSARY, glossary_csv(("mine", "手元")))
        out = self.assert_untouched(3, projects=(PROJECT, DEV))
        self.assertEqual(out.count("[local-terms]"), 1)

    def test_local_csv_of_either_side_is_reported(self):
        self.only("")
        for name in (GLOSSARY, DEV_GLOSSARY):
            self.local(name, glossary_csv(("block", "ブロック")))
        out = self.fetch_ok(projects=(PROJECT, DEV))
        for name in (GLOSSARY, DEV_GLOSSARY):
            self.assertEqual(out.count(f"手元の {name} は残している"), 1, out)

    def test_other_than_plugins_does_not_look_aside(self):
        for project in (OTHER, "meta/sample/stable"):
            with self.subTest(project=project):
                self.site.projects[project] = FakeProject(glossary=None)
                self.site.requests.clear()
                out = self.fetch_ok(projects=(project,))
                self.assertEqual([p for p, kind in self.site.requests if kind == "glossary"], [project])
                self.assertIn("用語集は無い", out)


class OutsideGitFuzzyTest(FetchTestCase):
    """fuzzy を直して Import したあとは、手元の -fuzzy.po の古い訳がサイトに無いのが普通。"""

    def setUp(self):
        super().setUp()
        self.fetch_ok()
        data = self.site.projects[PROJECT]
        data.fuzzy = []
        data.current = data.current + [entry("Old text", "直した訳")]

    def test_fixed_fuzzy_does_not_stop(self):
        self.fetch_ok()

    def test_fuzzy_not_on_translated_still_stops(self):
        self.local(FUZZY, po(*DEFAULT_FUZZY, entry("Mine", "手元だけ")))
        out = self.assert_untouched(3)
        self.assertIn(FUZZY, out)
        self.assertIn("1 件", out)

    def test_untranslated_and_translated_are_not_relaxed(self):
        for name in (UNTRANSLATED, TRANSLATED):
            with self.subTest(name=name):
                path = self.dir / name
                original = path.read_bytes()
                self.local(name, po(entry("Old text", "手元の訳")))
                out = self.assert_untouched(3)
                self.assertIn(name, out)
                path.write_bytes(original)


class FuzzyDroppedNoteTest(FetchTestCase):
    """git で確かめられないとき、-fuzzy.po の上書きで消える「数えない訳」を知らせる(止めない)。"""

    def setUp(self):
        super().setUp()
        self.fetch_ok()
        data = self.site.projects[PROJECT]
        data.fuzzy = []
        data.current = data.current + [entry("Old text", "直した訳")]
        self.site.requests.clear()

    def note(self, out: str) -> list[str]:
        return [line for line in out.splitlines() if line.startswith("注意") and FUZZY in line]

    def test_dropped_translation_is_reported(self):
        [note] = self.note(self.fetch_ok())
        for text in ("1 件", "Old text", "-fuzzy-blank.po", "直接直し"):
            self.assertIn(text, note)
        self.assertEqual((self.dir / FUZZY).read_bytes(), po())
        self.assertNotIn((PROJECT, "waiting"), self.site.requests)

    def test_restorable_by_git_is_not_reported(self):
        self.init_git()
        self.commit()
        self.assertEqual(self.note(self.fetch_ok()), [])

    def test_same_translation_on_translated_is_not_reported(self):
        self.local(FUZZY, po(entry("Old text", "直した訳")))
        self.assertEqual(self.note(self.fetch_ok()), [])

    def test_unchanged_fuzzy_is_not_reported(self):
        self.site.projects[PROJECT].fuzzy = list(DEFAULT_FUZZY)
        self.assertEqual(self.note(self.fetch_ok()), [])

    def test_translation_in_saved_waiting_is_not_reported(self):
        self.site.projects[PROJECT].waiting = list(DEFAULT_FUZZY)
        self.assertEqual(self.note(self.fetch_ok("--waiting")), [])

    def test_translation_in_waiting_fetched_by_a_check_is_not_reported(self):
        self.local(UNTRANSLATED, po(entry("Save changes", "変更を保存")))
        self.site.projects[PROJECT].waiting = [*DEFAULT_FUZZY, entry("Save changes", "変更を保存")]
        self.assertEqual(self.note(self.fetch_ok()), [])
        self.assertIn((PROJECT, "waiting"), self.site.requests)

    def test_forced_unreadable_fuzzy_is_reported_as_not_compared(self):
        path = self.local(FUZZY, po() + BROKEN_TAILS["閉じ引用符の無い msgstr"].encode("utf-8"))
        last = len(path.read_bytes().splitlines())
        # 読めない -fuzzy.po は、Import 済みかも確かめられないので unimported にも当たる
        [note] = self.note(self.fetch_ok("--force", "unsaved", "unimported"))
        self.assertIn("比べていない", note)
        self.assertIn(f"{last} 行目", note)


class FuzzyOverlapTest(FetchTestCase):
    """fuzzy と翻訳済みの重なりは、(原文+訳)で比べる。"""

    def test_other_translation_of_same_original_is_normal(self):
        data = self.site.projects[PROJECT]
        data.current = data.current + [entry("Old text", "翻訳済みの訳")]
        self.fetch_ok()

    def overlap(self, same: int, total: int) -> None:
        data = self.site.projects[PROJECT]
        data.fuzzy = [entry(f"Fuzzy {i}", "古い訳") for i in range(total)]
        data.current = data.current + data.fuzzy[:same]

    def test_quarter_of_same_translations_fails(self):
        self.overlap(3, 12)
        out = self.assert_untouched(1)
        self.assertIn("絞り込み", out)

    def test_less_than_quarter_passes(self):
        self.overlap(3, 13)
        self.fetch_ok()

    def test_small_overlap_with_exact_counts_passes(self):
        self.overlap(2, 4)
        self.fetch_ok()

    def test_small_overlap_with_count_gap_fails(self):
        for counts in ({"fuzzy": 5}, {"current": 3}):
            with self.subTest(counts=counts):
                self.overlap(2, 4)
                self.site.projects[PROJECT].current = DEFAULT_CURRENT + self.site.projects[PROJECT].fuzzy[:2]
                self.site.projects[PROJECT].counts = counts
                out = self.assert_untouched(1)
                self.assertIn("絞り込み", out)


WAITING = f"{STEM}-waiting.po"


class WaitingOptionTest(FetchTestCase):
    """--waiting を付けたときだけ、waiting の .po も保存する。"""

    def setUp(self):
        super().setUp()
        self.site.projects[PROJECT].waiting = [entry("Save changes", "変更を保存")]

    def test_saves_waiting(self):
        out = self.fetch_ok("--waiting")
        self.assertEqual((self.dir / WAITING).read_bytes(), self.site.projects[PROJECT].po("waiting"))
        self.assertIn(f"新規\t1 件\t{WAITING}", out)
        self.assertEqual(self.site.requests.count((PROJECT, "waiting")), 1)

    def test_not_saved_without_option(self):
        self.fetch_ok()
        self.assertFalse((self.dir / WAITING).exists())

    def test_empty_waiting_is_saved(self):
        self.site.projects[PROJECT].waiting = []
        self.fetch_ok("--waiting")
        self.assertEqual((self.dir / WAITING).read_bytes(), po())

    def test_counts_is_an_argument_error(self):
        code, out = self.run_main(PROJECT, "--counts", "--waiting")
        self.assertEqual(code, 2, out)
        self.assertEqual(self.site.requests, [])

    def test_waiting_count_unreadable(self):
        links = "".join(f"<a>{label} ({n})</a>" for label, n in (
            ("Untranslated", 2), ("Fuzzy", 1), ("Translated", 2)))
        self.site.overrides[(PROJECT, "counts")] = Response(body=links.encode("utf-8"))
        self.assertIn("Waiting の件数を読めない", self.assert_untouched(1, "--waiting"))

    def test_waiting_checks(self):
        data = self.site.projects[PROJECT]
        for response in (
            Response(500, b"error"),
            Response(body=b"<html></html>", filename=f"{STEM}.po"),
            Response(body=po(entry("Save changes")), filename=f"{STEM}.po"),
            Response(body=po(*DEFAULT_CURRENT), filename=f"{STEM}.po"),  # 翻訳済みと重なる
        ):
            with self.subTest(body=response.body[-30:]):
                self.site.overrides = {(PROJECT, "waiting"): response}
                data.counts = {"waiting": 0}
                self.assert_untouched(1, "--waiting")
        self.site.overrides = {}
        data.counts = {"waiting": 30}
        self.assertIn("件数が合わない", self.assert_untouched(1, "--waiting"))

    def test_small_count_gap_is_noted(self):
        self.site.projects[PROJECT].counts = {"waiting": 3}
        self.assertIn("注意: 件数が合わない", self.fetch_ok("--waiting"))

    def test_fetched_once_with_suspects(self):
        self.fetch_ok()
        self.local(UNTRANSLATED, po(entry("Save changes", "変更を保存")))
        self.site.requests.clear()
        self.fetch_ok("--waiting")
        self.assertEqual(self.site.requests.count((PROJECT, "waiting")), 1)

    def test_order_only_difference_is_not_a_change(self):
        data = self.site.projects[PROJECT]
        data.waiting = [entry("Save changes", "変更を保存"), entry("Delete", "削除")]
        self.fetch_ok("--waiting")
        data.waiting = list(reversed(data.waiting))
        self.assertNotIn("更新", self.fetch_ok("--waiting"))

    def test_uncommitted_waiting_stops(self):
        self.init_git()
        self.fetch_ok("--waiting")
        self.commit()
        self.local(WAITING, po(entry("Delete", "手元のメモ")))
        out = self.assert_untouched(3, "--waiting")
        self.assertIn(WAITING, out)

    def test_outside_git_local_only_translation_stops(self):
        self.fetch_ok("--waiting")
        self.local(WAITING, po(entry("Delete", "手元だけ")))
        out = self.assert_untouched(3, "--waiting")
        self.assertIn("[unsaved]", out)
        self.assertIn(WAITING, out)

    def test_waiting_file_is_not_an_unimported_target(self):
        self.init_git()
        self.fetch_ok("--waiting")
        self.commit()
        self.site.projects[PROJECT].waiting = []
        out = self.fetch_ok("--waiting")
        self.assertNotIn("unimported", out)

    def test_restored_when_a_later_replace_fails(self):
        self.init_git()
        self.fetch_ok("--waiting")
        self.commit()
        self.change_site()
        self.site.projects[PROJECT].waiting = [entry("Delete", "削除")]
        real = os.replace
        targets = []

        def replace(source, target):
            targets.append(Path(target).name)
            if Path(target).name == GLOSSARY:
                raise PermissionError("locked")
            real(source, target)

        with mock.patch.object(fetch_po.os, "replace", replace):
            self.assert_untouched(1, "--waiting")
        self.assertIn(WAITING, targets)


class StaleGlossaryTest(FetchTestCase):
    """今回取った側と違う名前の用語集が手元に残っていれば、知らせる。"""

    def setUp(self):
        super().setUp()
        self.site.projects[DEV] = FakeProject()

    def put(self, name: str) -> Path:
        return self.local(name, glossary_csv(("old", "古い")))

    def notes(self, out: str) -> list[str]:
        return [line for line in out.splitlines() if "po_chunk.py" in line]

    def test_other_side_is_gone_from_site(self):
        self.site.projects[PROJECT].glossary = None
        path = self.put(GLOSSARY)
        out = self.fetch_ok()
        [note] = self.notes(out)
        self.assertIn(GLOSSARY, note)
        self.assertIn("サイトには無い", note)
        self.assertNotIn("かもしれない", note)
        for text in ("手元だけの語", "ユーザーに確かめて", "消すか別の場所に移す"):
            self.assertIn(text, note)
        self.assertEqual(path.read_bytes(), glossary_csv(("old", "古い")))

    def test_other_side_is_not_checked(self):
        self.put(DEV_GLOSSARY)
        out = self.fetch_ok()
        [note] = self.notes(out)
        self.assertIn(DEV_GLOSSARY, note)
        self.assertIn("かもしれない", note)
        self.assertIn(f"{DEV} も指定して取ると", note)
        self.assertNotIn((DEV, "glossary"), self.site.requests)

    def test_both_fetched(self):
        self.fetch_ok(projects=(PROJECT, DEV))
        self.assertEqual(self.notes(self.fetch_ok(projects=(PROJECT, DEV))), [])

    def test_shared_glossary_reports_once(self):
        self.site.projects[PROJECT].glossary = None
        self.put(GLOSSARY)
        for projects in ((PROJECT, DEV), (DEV, PROJECT)):
            with self.subTest(projects=projects):
                out = self.fetch_ok(projects=projects)
                self.assertEqual(len(self.notes(out)), 1, out)

    def test_no_local_file(self):
        self.assertEqual(self.notes(self.fetch_ok()), [])


class TranslatedDifferenceTest(FetchTestCase):
    """-translated.po を更新するとき、手元と違う訳を知らせる(止めない)。"""

    def seed(self, *entries: str) -> None:
        self.init_git()
        self.fetch_ok()
        self.local(TRANSLATED, po(*entries))
        self.commit()

    def note(self, out: str) -> list[str]:
        return [line for line in out.splitlines() if line.startswith("注意") and "訳が違う" in line]

    def test_different_translation_is_reported(self):
        self.seed(entry("Cancel", "取り消し"), entry("Close", "閉じる"))
        out = self.fetch_ok()
        [note] = self.note(out)
        for text in ("1 件", TRANSLATED, "Cancel", "Import し忘れ", "ほかの人", "git", "承認待ち", "--waiting"):
            self.assertIn(text, note)
        self.assertEqual((self.dir / TRANSLATED).read_bytes(), po(*DEFAULT_CURRENT))
        self.assertNotIn((PROJECT, "waiting"), self.site.requests)

    def test_originals_on_one_side_only_are_not_counted(self):
        self.seed(entry("Cancel", "キャンセル"), entry("Mine", "手元だけ"))
        self.assertEqual(self.note(self.fetch_ok()), [])

    def test_without_git_restore(self):
        self.fetch_ok()
        self.local(TRANSLATED, po(entry("Cancel", "取り消し")))
        [note] = self.note(self.fetch_ok("--force", "unsaved"))
        self.assertNotIn("git", note)

    def test_waiting_is_not_a_cause_after_it_was_excluded(self):
        self.seed(entry("Cancel", "取り消し"), entry("Close", "閉じる"))
        [note] = self.note(self.fetch_ok("--waiting"))
        self.assertNotIn("承認待ち", note)
        self.assertNotIn("--waiting", note)

    def test_translation_in_fetched_waiting_is_not_counted(self):
        self.seed(entry("Cancel", "取り消し"), entry("Close", "閉じる"))
        self.site.projects[PROJECT].waiting = [entry("Cancel", "取り消し")]
        self.assertEqual(self.note(self.fetch_ok("--waiting")), [])


BROKEN_TAILS = {
    "閉じ引用符の無い msgstr": '\nmsgid "Save changes"\nmsgstr "作業中の訳\n',
    "閉じ引用符の無い継続行": '\nmsgid "Save changes"\nmsgstr ""\n"作業中の訳\n',
    "引用符の無い裸の行": '\nmsgid "Save changes"\nmsgstr ""\n作業中の訳\n',
    "前にフィールドの無い継続行": '\n"作業中の訳"\n',
}


class BrokenLocalPoTest(FetchTestCase):
    """手元の .po に読めない行があるときは、「訳なし」とみなさない。"""

    def broken(self, tail: str) -> bytes:
        return po() + tail.encode("utf-8")

    def test_outside_git_stops(self):
        self.fetch_ok()
        self.change_site()
        for label, tail in BROKEN_TAILS.items():
            with self.subTest(label=label):
                path = self.local(TRANSLATED, self.broken(tail))
                out = self.assert_untouched(3)
                self.assertIn("[unsaved]", out)
                self.assertIn(TRANSLATED, out)
                last = len(path.read_bytes().splitlines())
                self.assertIn(f"{last} 行目", out)

    def test_committed_untranslated_stops_as_unimported(self):
        self.init_git()
        self.fetch_ok()
        self.commit()
        for label, tail in BROKEN_TAILS.items():
            with self.subTest(label=label):
                self.local(UNTRANSLATED, self.broken(tail))
                self.commit()
                out = self.assert_untouched(3)
                self.assertIn("[unimported]", out)
                self.assertIn("行目", out)
                self.assertNotIn("[unsaved]", out)

    def uncompared(self, out: str) -> str:
        self.assertNotIn("訳が違う", out)
        [note] = [line for line in out.splitlines() if "比べていない" in line]
        self.assertTrue(note.startswith("注意"), note)
        self.assertIn(TRANSLATED, note)
        return note

    def test_committed_broken_translated_is_updated_with_note(self):
        self.init_git()
        self.fetch_ok()
        path = self.local(TRANSLATED, self.broken(BROKEN_TAILS["閉じ引用符の無い msgstr"]))
        last = len(path.read_bytes().splitlines())
        self.commit()
        note = self.uncompared(self.fetch_ok())
        self.assertIn(f"{last} 行目", note)
        self.assertIn("git", note)
        self.assertEqual(path.read_bytes(), po(*DEFAULT_CURRENT))

    def test_forced_broken_translated_outside_git(self):
        self.fetch_ok()
        self.local(TRANSLATED, self.broken(BROKEN_TAILS["引用符の無い裸の行"]))
        note = self.uncompared(self.fetch_ok("--force", "unsaved"))
        self.assertIn("行目", note)
        self.assertNotIn("git", note)

    def test_translated_that_is_not_utf8(self):
        self.init_git()
        self.fetch_ok()
        self.local(TRANSLATED, "msgid".encode("utf-16"))
        self.commit()
        self.assertNotIn("行目", self.uncompared(self.fetch_ok()))

    def test_valid_syntax_does_not_stop(self):
        data = self.site.projects[PROJECT]
        data.current = data.current + [
            entry("%d item", "%d件", plural="%d items"),
            '#. comment\nmsgctxt "long"\nmsgid ""\n"Long "\n"text"\nmsgstr ""\n"長い"\n"文"\n',
            entry("Line\u2028separator", "行\u2028区切り"),
        ]
        self.fetch_ok()
        body = po(*data.current, '#~ msgid "gone"\n#~ msgstr "消えた"\n')
        self.local(TRANSLATED, b"\xef\xbb\xbf" + body.replace(b"\n", b"\r\n"))
        out = self.fetch_ok()
        self.assertIn(f"更新\t{len(data.current)} 件\t{TRANSLATED}", out)


HTML_TAIL = b"\n<br />\n<b>Fatal error</b>: something went wrong\n"
BARE_LINE = "Fatal error: something went wrong\n".encode("utf-8")


class BrokenSitePoTest(FetchTestCase):
    """サイトから取った .po に読めない行があれば、件数が合っていても保存しない。"""

    def broken_bodies(self, entries: list) -> dict[str, bytes]:
        return {
            "後ろに HTML": po(*entries) + HTML_TAIL,
            "途中に裸の行": po(entries[0]) + BARE_LINE + b"\n" + "\n".join(entries[1:]).encode("utf-8"),
        }

    def check(self, status: str, entries: list, *extra: str) -> None:
        for label, body in self.broken_bodies(entries).items():
            with self.subTest(status=status, label=label):
                self.site.overrides = {(PROJECT, status): Response(body=body, filename=f"{STEM}.po")}
                out = self.assert_untouched(1, *extra)
                line = next(
                    number for number, text in enumerate(body.split(b"\n"), 1)
                    if text.startswith((b"<br", b"Fatal")))
                self.assertIn(f"読めない行がある({line} 行目)", out)

    def test_saved_states(self):
        self.fetch_ok()
        self.change_site()
        data = self.site.projects[PROJECT]
        for status in ("untranslated", "fuzzy", "current"):
            self.check(status, getattr(data, status))

    def test_waiting_with_option(self):
        self.fetch_ok()
        waiting = [entry("Save changes", "変更を保存"), entry("Delete", "削除")]
        self.site.projects[PROJECT].waiting = waiting
        self.check("waiting", waiting, "--waiting")

    def test_waiting_fetched_on_demand(self):
        self.fetch_ok()
        self.local(UNTRANSLATED, po(entry("Save changes", "変更を保存")))
        waiting = [entry("Save changes", "変更を保存"), entry("Delete", "削除")]
        self.site.projects[PROJECT].waiting = waiting
        self.check("waiting", waiting, "--force", "unsaved")

    def test_valid_syntax_passes(self):
        data = self.site.projects[PROJECT]
        data.current = data.current + [
            entry("%d item", "%d件", plural="%d items"),
            '#. comment\nmsgctxt "long"\nmsgid ""\n"Long "\n"text"\nmsgstr ""\n"長い"\n"文"\n',
            entry("Line\u2028separator", "行\u2028区切り"),
        ]
        body = po(*data.current, '#~ msgid "gone"\n#~ msgstr "消えた"\n')
        self.site.overrides[(PROJECT, "current")] = Response(body=body, filename=f"{STEM}.po")
        self.fetch_ok()
        self.assertEqual((self.dir / TRANSLATED).read_bytes(), body)


# 行ごとには正しいが、原文と結びつかないもの: (末尾に足す内容, 指す行が最後の行から何行前か)
UNBOUND_TAILS = {
    "msgid の無い msgstr": ('\nmsgstr "作業中の訳"\n', 0),
    "msgctxt だけで msgid が無い": ('\nmsgctxt "c"\nmsgstr "作業中の訳"\n', 0),
    "ヘッダーに続く 2 つ目の msgstr": ('msgstr "作業中の訳"\n', 0),
    "前のエントリーに続く 2 つ目の msgstr": ('\nmsgid "Delete"\nmsgstr ""\nmsgstr "作業中の訳"\n', 0),
    "2 つ目の空の msgid": ('\nmsgid ""\nmsgstr "作業中の訳"\n', 0),
    "msgctxt があって msgid が空": ('\nmsgctxt "c"\nmsgid ""\nmsgstr "作業中の訳"\n', 0),
    "msgstr の無い msgid": ('\nmsgid "Save changes"\n', 0),
    "空行で msgid と離れた msgstr": ('\nmsgid "Save changes"\n\nmsgstr "作業中の訳"\n', 2),
    "msgid が 2 行": ('\nmsgid "A"\nmsgid "B"\nmsgstr "作業中の訳"\n', 1),
    "msgid_plural の無い msgstr[0]": ('\nmsgid "a"\nmsgstr[0] "作業中の訳"\n', 0),
    "msgstr のあとの msgid_plural": ('\nmsgid "a"\nmsgstr "作業中の訳"\nmsgid_plural "as"\n', 1),
    "番号の重なる msgstr[0]": (
        '\nmsgid "a"\nmsgid_plural "as"\nmsgstr[0] "訳"\nmsgstr[0] "作業中の訳"\n', 0),
}


class UnboundMsgstrTest(FetchTestCase):
    """空でない msgstr は、原文のあるエントリーか先頭のヘッダーに結びついていること。"""

    def cases(self, base: bytes) -> list[tuple[str, bytes, int]]:
        """(名前, 内容, 指すはずの行番号)。"""
        result = []
        for label, (tail, back) in UNBOUND_TAILS.items():
            body = base + tail.encode("utf-8")
            result.append((label, body, len(body.splitlines()) - back))
        return result

    def test_local_outside_git_stops(self):
        self.fetch_ok()
        self.change_site()
        for label, body, line in self.cases(po()):
            with self.subTest(label=label):
                self.local(UNTRANSLATED, body)
                out = self.assert_untouched(3)
                self.assertIn("[unsaved]", out)
                self.assertIn(f"{UNTRANSLATED}({line} 行目)", out)

    def test_local_committed_untranslated_stops(self):
        self.init_git()
        self.fetch_ok()
        self.commit()
        for label, body, line in self.cases(po()):
            with self.subTest(label=label):
                self.local(UNTRANSLATED, body)
                self.commit()
                out = self.assert_untouched(3)
                self.assertIn("[unimported]", out)
                self.assertIn(f"{line} 行目", out)

    def test_site_response_fails(self):
        self.fetch_ok()
        self.change_site()
        for label, body, line in self.cases(po(*self.site.projects[PROJECT].current)):
            with self.subTest(label=label):
                self.site.overrides = {(PROJECT, "current"): Response(body=body, filename=f"{STEM}.po")}
                self.assertIn(f"読めない行がある({line} 行目)", self.assert_untouched(1))

    def test_valid_files_pass(self):
        no_blank = b"".join(line for line in po(
            entry("One", "一"), entry("Two"), entry("Three", "三", ctxt="c")
        ).splitlines(True) if line.strip() and not line.startswith(b"#:"))
        valid = {
            "空行なし": no_blank,
            "ヘッダーだけ": po(),
            "ヘッダーの前のコメント": b"# comment\n\n#, fuzzy\n" + po(entry("One")),
            "訳が空": po(entry("One"), entry("%d item", plural="%d items"), entry("", ctxt="c")),
            "2 つ目の空の msgid で訳も空": po('msgid ""\nmsgstr ""\n'),
            "複数形": po('msgid "a"\nmsgid_plural "as"\nmsgstr[0] "訳"\nmsgstr[1] "訳"\n'),
            "複数行と msgctxt": po('msgctxt "c"\nmsgid ""\n"Long"\n# between\nmsgstr ""\n"長い"\n'),
            "廃止エントリー": po(entry("One", "一"), '#~ msgid "gone"\n#~ msgstr "消えた"\n'),
        }
        for label, body in valid.items():
            with self.subTest(label=label):
                self.assertIsNone(fetch_po.unreadable_line(body.decode("utf-8")))


HEAD = "en,ja,pos,description\n"
BROKEN_GLOSSARIES = {
    "見出しが無い": "custom,独自の訳,noun,\nblock,ブロック,noun,\n",
    "見出しの前に空行": "\ncustom,独自の訳,noun,\n",
    "見出しの行に語が続く": "en,ja,pos,description,custom,独自の訳,noun,\nblock,ブロック,noun,\n",
    "閉じ引用符が無い": HEAD + 'block,ブロック,noun,"\ncustom,独自の訳,noun,\n',
    "離れた行の引用符で閉じる": HEAD + 'block,ブロック,noun,"\ncustom,独自の訳,noun,\nx,"y",noun,\n',
    "1 行に 2 語": HEAD + "block,ブロック,noun,,custom,独自の訳,noun,\n",
    "見出しの前に空行があり、後に見出し": "\n" + HEAD + "custom,独自の訳,noun,\n",
    "見出しの閉じ引用符が無い": '"' + HEAD + "custom,独自の訳,noun,\n",
    "見出しの 4 列目が違う": "en,ja,pos,descriptionfoo\ncustom,独自の訳,noun,\n",
}

QUOTED_GLOSSARY = '"en","ja","pos","description"\n"block","ブロック","noun",""\n'.encode("utf-8")


class BrokenGlossaryTest(FetchTestCase):
    """見出しが無い、行が飲み込まれるなど、手元だけの語が見えなくなる用語集は読めないものとする。"""

    def test_outside_git_stops(self):
        self.fetch_ok()
        for label, text in BROKEN_GLOSSARIES.items():
            with self.subTest(label=label):
                self.local(GLOSSARY, text.encode("utf-8"))
                out = self.assert_untouched(3)
                for part in ("[unsaved]", "[local-terms]", "手元の用語集を読め", GLOSSARY):
                    self.assertIn(part, out)

    def test_committed_stops(self):
        self.init_git()
        self.fetch_ok()
        self.commit()
        for label, text in BROKEN_GLOSSARIES.items():
            with self.subTest(label=label):
                self.local(GLOSSARY, text.encode("utf-8"))
                self.commit()
                out = self.assert_untouched(3)
                self.assertIn("[local-terms]", out)
                self.assertIn("手元の用語集を読めず", out)
                self.assertNotIn("[unsaved]", out)

    def check_passes(self, commit: bool):
        if commit:
            self.init_git()
        self.fetch_ok()
        valid = {
            "0 バイト": b"",
            "見出しだけ": HEAD.encode(),
            "BOM と CRLF": b"\xef\xbb\xbf" + glossary_csv(("block", "ブロック")).replace(b"\n", b"\r\n"),
            "末尾の空の列と空行": (HEAD + "block,ブロック,noun,,,\n\n").encode("utf-8"),
        }
        for label, body in valid.items():
            with self.subTest(label=label):
                self.local(GLOSSARY, body)
                if commit:
                    self.commit()
                self.fetch_ok()

    def test_quoted_newline_and_comma_are_readable(self):
        body = (HEAD + 'block,ブロック,noun,"a, b\n""c"""\n').encode("utf-8")
        self.assertEqual(fetch_po.glossary_rows(body), [("block", "ブロック", "noun", 'a, b\n"c"')])

    def test_quoted_local_csv_is_readable(self):
        self.fetch_ok()
        self.change_site()
        self.local(GLOSSARY, QUOTED_GLOSSARY)
        self.fetch_ok()

    def test_quoted_site_csv_is_readable(self):
        self.site.overrides[(PROJECT, "glossary")] = Response(
            body=QUOTED_GLOSSARY, filename=f"{STEM}-glossary.csv")
        self.fetch_ok()
        self.assertEqual((self.dir / GLOSSARY).read_bytes(), QUOTED_GLOSSARY)
        self.assertEqual(fetch_po.glossary_terms(QUOTED_GLOSSARY), ["block"])

    def test_header_with_trailing_empty_columns_is_readable(self):
        body = "en,ja,pos,description,,\nblock,ブロック,noun,,,\n".encode("utf-8")
        self.assertEqual(fetch_po.glossary_rows(body), [("block", "ブロック", "noun", "")])

    def test_html_with_quotes_is_not_a_glossary(self):
        self.fetch_ok()
        self.change_site()
        for body in (b'<script>{"@context":"x","a":"b"}</script>', b'<a href="x">"a"b</a>\n'):
            with self.subTest(body=body):
                self.site.overrides[(PROJECT, "glossary")] = Response(body=body, filename=f"{STEM}-glossary.csv")
                self.assertIn("CSV ではない内容が返った", self.assert_untouched(1))

    def test_valid_local_passes_outside_git(self):
        self.check_passes(commit=False)

    def test_valid_local_passes_committed(self):
        self.check_passes(commit=True)

    def test_site_csv_with_backslash_quote(self):
        # GlotPress は、バックスラッシュの直後でも引用符を重ねて出力する
        body = (HEAD + 'block,ブロック,noun,"say \\""a, b, c, d, e\\"" here"\n').encode("utf-8")
        self.site.overrides[(PROJECT, "glossary")] = Response(body=body, filename=f"{STEM}-glossary.csv")
        self.fetch_ok()
        self.assertEqual((self.dir / GLOSSARY).read_bytes(), body)

    def test_broken_site_csv_fails(self):
        self.fetch_ok()
        self.change_site()
        for label, text in BROKEN_GLOSSARIES.items():
            with self.subTest(label=label):
                self.site.overrides = {(PROJECT, "glossary"): Response(
                    body=text.encode("utf-8"), filename=f"{STEM}-glossary.csv")}
                self.assertIn("用語集の CSV", self.assert_untouched(1))


class WriteTest(FetchTestCase):
    def setUp(self):
        super().setUp()
        self.init_git()
        self.fetch_ok()
        self.commit()
        self.change_site()

    def failing_replace(self, error: BaseException, at: int = 2):
        real = os.replace
        calls = []

        def replace(source, target):
            calls.append(target)
            if len(calls) == at:
                raise error
            real(source, target)

        return mock.patch.object(fetch_po.os, "replace", replace)

    def test_restores_when_second_replace_fails(self):
        with self.failing_replace(PermissionError("locked")):
            out = self.assert_untouched(1)
        self.assertIn("失敗", out)

    def test_restores_on_keyboard_interrupt(self):
        with self.failing_replace(KeyboardInterrupt()):
            self.assert_untouched(1)

    def test_removes_new_files(self):
        (self.dir / UNTRANSLATED).unlink()
        with self.failing_replace(PermissionError("locked"), at=3):
            self.assert_untouched(1)

    def test_removes_new_dir(self):
        parent = self.dir / "new" / "deeper"
        before = self.snapshot()
        with self.failing_replace(PermissionError("locked")):
            code, out = self.run_main(PROJECT, "--dir", str(parent))
        self.assertEqual(code, 1, out)
        self.assertEqual(self.snapshot(), before)

    def test_reports_files_that_cannot_be_restored(self):
        real = os.replace
        calls = []

        def replace(source, target):
            calls.append(target)
            if len(calls) >= 2:
                raise PermissionError("locked")
            real(source, target)

        with mock.patch.object(fetch_po.os, "replace", replace):
            code, out = self.fetch()
        self.assertEqual(code, 1, out)
        self.assertIn(f"戻せなかったファイル: {Path(calls[0]).name}", out)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
