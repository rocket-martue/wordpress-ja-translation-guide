#!/usr/bin/env python3
"""translate.wordpress.org から日本語の .po と Project Glossary の CSV を取得して、フォルダに置く。

ログインは使わない。Import(アップロード)はしない。

使い方:
    python /path/to/fetch_po.py wp-plugins/{slug}/stable wp-plugins/{slug}/stable-readme --dir path/to/folder
    python /path/to/fetch_po.py wp-plugins/{slug}/stable --counts

プロジェクトは https://translate.wordpress.org/projects/ に続く部分で指定する
(wp-themes/{slug}、meta/wordcamp、wp/dev など)。

保存するファイル(名前の前半はサイトが返したもの):
    *-untranslated.po / *-fuzzy.po / *-translated.po    状態ごとの .po
    *-glossary.csv                                      Project Glossary(あるプロジェクトだけ。-readme では取らない)

プラグインの用語集は stable と dev のどちらにあるか決まっていないので、指定した側に無ければ
もう片方から取る(ファイル名はサイトが返したもの)。

全部の取得と確認が済んでから、まとめて置き換える。中身が変わらないファイル(改行コード、
エントリーの並び順、ヘッダーの PO-Revision-Date / X-Generator だけの違いを含む)は書き換えない。

上書きすると困るものがあるときは止まる。名前を --force に挙げたものだけは、承知のうえで上書きする:
    unsaved      git で元に戻せない(未コミット・未追跡・ignore)。git で確かめられないときは、
                 手元の訳のうち、今回取った .po にも waiting にも同じ訳が無いものがあるとき、
                 手元の用語集に、サイトに同じ行が無いものがあるとき
                 (手元の -fuzzy.po は、原文が翻訳済みにあるものを除く)
    unimported   Import し忘れの疑い(手元で訳した原文が、サイトでは未翻訳か fuzzy のまま。
                 同じ訳が翻訳済みか waiting にあるものは除く)
    local-terms  手元の用語集にだけある原語がある

終了コード:
    0 = 完了
    1 = 取得・確認・書き込みの失敗(手元のファイルは変えない。戻せないときはファイル名を出す)
    2 = 引数の間違い
    3 = 上書きすると困るものがあって停止(手元のファイルは変えない)

標準ライブラリだけで動く。Python 3.10 以上。同じディレクトリの po_chunk.py を import する。
"""
from __future__ import annotations

import argparse
import csv
import html
import http.client
import io
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

# 同じディレクトリの Skill スクリプトを読み込む。.po のフィールド分け(msgctxt を含む)を
# po_chunk.py と一致させるため
sys.path.insert(0, str(Path(__file__).resolve().parent))
import po_chunk  # noqa: E402

BASE_URL = "https://translate.wordpress.org/projects"
USER_AGENT = (
    "wordpress-ja-translation-guide fetch_po.py "
    "(+https://github.com/rocket-martue/wordpress-ja-translation-guide)"
)
WAIT_SECONDS = 1          # リクエストの間隔
TIMEOUT_SECONDS = 120
GIT = "git"

# サイト側の状態名 -> 翻訳ページの表示名
LABELS = {
    "untranslated": "Untranslated",
    "fuzzy": "Fuzzy",
    "current": "Translated",
    "waiting": "Waiting",
    "changesrequested": "Changes requested",
}
# 保存する状態 -> ファイル名の接尾辞
SUFFIXES = {"untranslated": "untranslated", "fuzzy": "fuzzy", "current": "translated"}
# サイトの件数とのずれの許容(件数と割合の大きいほう)
COUNT_GAP_MIN = 5
COUNT_GAP_PERCENT = 5
FORCE_REASONS = ("unsaved", "unimported", "local-terms")

# (msgctxt, msgid, msgid_plural)
Key = tuple[str, str, str]
Entry = tuple[Key, tuple[str, ...]]


class FetchError(Exception):
    """取得または確認に失敗した。"""


class WriteError(Exception):
    """書き込みに失敗した。unrestored は元の内容に戻せなかったファイル名。"""

    def __init__(self, cause: BaseException, unrestored: list[str]):
        super().__init__(str(cause) or type(cause).__name__)
        self.unrestored = unrestored


@dataclass
class SiteFile:
    """サイトから取った 1 ファイル。entries は .po のエントリー(用語集では空)。"""
    name: str
    body: bytes
    count: int
    entries: list[Entry]


@dataclass
class Project:
    name: str
    po: dict[str, SiteFile]        # 状態名 -> ファイル
    glossary: SiteFile | None
    waiting: set[Entry] | None = None  # 必要になったときだけ waiting_entries() が取る
    shared_glossary: bool = False      # 用語集を、先に指定したプロジェクトの側で扱う
    counts: dict[str, int] | None = None  # 翻訳ページの件数

    def files(self) -> list[SiteFile]:
        return [*self.po.values(), *([self.glossary] if self.glossary else [])]


@dataclass
class Problem:
    reason: str      # FORCE_REASONS のどれか
    message: str


# ---------------------------------------------------------------------------
# 取得
# ---------------------------------------------------------------------------

def fetch(url: str, allow_404: bool = False) -> tuple[bytes, str] | None:
    """(本文, Content-Disposition のファイル名) を返す。allow_404 のときの 404 は None。"""
    time.sleep(WAIT_SECONDS)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
            name = response.headers.get_filename() or ""
    except urllib.error.HTTPError as error:
        if allow_404 and error.code == 404:
            return None
        message = f"HTTP {error.code}: {url}"
        if error.code == 429:
            message += "\nアクセスが多すぎるため断られた。少し時間をおいてから実行し直す"
        raise FetchError(message) from error
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise FetchError(f"接続できないか、応答が途中で切れた ({error}): {url}") from error
    return body, name


def page_url(project: str) -> str:
    return f"{BASE_URL}/{project}/ja/default/"


def site_counts(project: str) -> dict[str, int]:
    """翻訳ページに出ている状態ごとの件数。保存する 3 状態は読めないと失敗。"""
    body = fetch(page_url(project))[0]
    text = html.unescape(body.decode("utf-8", errors="replace")).replace("\xa0", " ")
    counts: dict[str, int] = {}
    for status, label in LABELS.items():
        match = re.search(rf">\s*{label} \(([\d,]+)\)", text)
        if match:
            counts[status] = int(match[1].replace(",", ""))
        elif status in SUFFIXES:
            raise FetchError(f"翻訳ページから {label} の件数を読めない: {project}")
    return counts


def format_counts(counts: dict[str, int]) -> str:
    return " / ".join(f"{LABELS[status]} {number}" for status, number in counts.items())


def safe_name(name: str, ending: str) -> str:
    """サイトが返したファイル名を、そのままパスに使ってよいか確かめる。"""
    if not re.fullmatch(rf"[A-Za-z0-9._-]+{re.escape(ending)}", name):
        raise FetchError(f"想定外のファイル名が返った: {name!r}")
    return name


# ---------------------------------------------------------------------------
# .po
# ---------------------------------------------------------------------------

def parse_po(text: str) -> tuple[str | None, list[Entry]]:
    """(ヘッダーの msgstr, エントリー) を返す。ヘッダーが無ければ None。廃止エントリー(#~)は除く。"""
    header: str | None = None
    entries: list[Entry] = []
    fields: dict[str, str] = {}
    strings: list[str] = []

    def flush() -> None:
        nonlocal header, fields, strings
        if strings and "msgid" in fields:
            if fields["msgid"]:
                key = (fields.get("msgctxt", ""), fields["msgid"], fields.get("msgid_plural", ""))
                entries.append((key, tuple(strings)))
            elif "msgctxt" not in fields:
                header = strings[0]
        fields, strings = {}, []

    for _lineno, kind, value in po_chunk.po_fields(text):
        # 空行が無くても、msgstr のあとのコメント・msgctxt・msgid は次のエントリー
        if kind == "blank" or (strings and kind in ("comment", "msgctxt", "msgid")):
            flush()
        if kind == "msgstr":
            strings.append(value)
        elif kind not in ("blank", "comment"):
            fields[kind] = value
    flush()
    return header, entries


def site_entries(body: bytes, label: str) -> list[Entry]:
    """サイトから取った内容が .po であることを確かめて、エントリーを返す。"""
    try:
        header, entries = parse_po(body.decode("utf-8-sig"))
    except UnicodeDecodeError as error:
        raise FetchError(f"UTF-8 で読めない内容が返った: {label}") from error
    if header is None or "Content-Type: text/plain" not in header:
        raise FetchError(f".po ではない内容が返った: {label}")
    return entries


def fetch_po(project: str, status: str) -> tuple[str, bytes, list[Entry]]:
    """指定した状態の .po を取り、状態の絞り込みが効いているかを訳の有無で確かめる。"""
    query = urllib.parse.urlencode({"format": "po", "filters[status]": status})
    body, name = fetch(f"{BASE_URL}/{project}/ja/default/export-translations/?{query}")
    label = f"{project} {status}"
    entries = site_entries(body, label)
    name = safe_name(name, "-ja.po")
    translated = sum(1 for _key, strings in entries if any(strings))
    if status == "untranslated" and translated:
        raise FetchError(f"状態の絞り込みが効いていない(訳のあるエントリーが {translated} 件): {label}")
    if status != "untranslated" and translated < len(entries):
        raise FetchError(
            f"状態の絞り込みが効いていない(訳の無いエントリーが {len(entries) - translated} 件): {label}")
    return name, body, entries


def check_count(label: str, found: int, expected: int) -> None:
    """サイトの件数との差を確かめる。大きな欠けに気づくためのもの。"""
    gap = abs(found - expected)
    if not gap:
        return
    message = f"件数が合わない: {label} サイト {expected} / ファイル {found}"
    if gap > max(COUNT_GAP_MIN, expected * COUNT_GAP_PERCENT / 100):
        raise FetchError(message)
    print(f"注意: {message}")


def download_glossary(project: str) -> SiteFile | None:
    """用語集 CSV。無いプロジェクトは 404 なので None。"""
    result = fetch(f"{BASE_URL}/{project}/ja/default/glossary/-export/", allow_404=True)
    if result is None:
        return None
    body, name = result
    if not body.startswith(b"en,ja,pos,description"):
        raise FetchError(f"用語集の CSV ではない内容が返った: {project}")
    try:
        terms = glossary_terms(body)
    except (UnicodeDecodeError, csv.Error) as error:
        raise FetchError(f"用語集の CSV を読めない: {project} ({error})") from error
    return SiteFile(safe_name(name, "-ja-glossary.csv"), body, len(terms), [])


def other_side(project: str) -> str | None:
    """プラグインの stable に対する dev、dev に対する stable。それ以外は None。"""
    segments = project.split("/")
    if len(segments) == 3 and segments[0] == "wp-plugins":
        other = {"stable": "dev", "dev": "stable"}.get(segments[2])
        if other:
            return f"{segments[0]}/{segments[1]}/{other}"
    return None


def find_glossary(project: str, glossaries: dict[str, SiteFile | None]) -> SiteFile | None:
    """プロジェクトの用語集。プラグインは、無ければ stable / dev のもう片方を見る。

    glossaries は取得済みの結果(同じ用語集を 2 回取らないためのもの)。
    """
    for source in filter(None, (project, other_side(project))):
        if source not in glossaries:
            glossaries[source] = download_glossary(source)
        found = glossaries[source]
        if found:
            if source != project:
                print(f"{project}: 用語集は {source} から取った")
            return found
    print(f"{project}: 用語集は無い")
    return None


def download_project(project: str, glossaries: dict[str, SiteFile | None]) -> Project:
    counts = site_counts(project)
    print(f"{project}: {format_counts(counts)}")
    po: dict[str, SiteFile] = {}
    for status, suffix in SUFFIXES.items():
        name, body, entries = fetch_po(project, status)
        check_count(f"{project} {status}", len(entries), counts[status])
        po[status] = SiteFile(f"{name[:-len('.po')]}-{suffix}.po", body, len(entries), entries)

    # 翻訳済みか fuzzy の絞り込みだけが効かないときは、訳の有無では気づけない。
    # 同じ原文に翻訳済みと別の訳の fuzzy が並ぶことはあるので、(原文, 訳) で比べる。
    # 絞り込みが効いていなくても waiting の訳に置き換わって一致が減ることがあるので、基準は 4 分の 1
    fuzzy = po["fuzzy"].entries
    current = set(po["current"].entries)
    overlap = sum(1 for entry in fuzzy if entry in current)
    # fuzzy が数件だと偶然の 1 件でも基準に届くので、重なりが 3 件未満で両方の件数がサイトの表示と
    # ぴったり同じなら通す。両方を見るのは、片方の絞り込みだけが効かないと、そのファイルの件数しか
    # ずれないため(翻訳済みの件数だけでは、fuzzy の側が効いていないことに気づけない)
    exact = all(len(po[status].entries) == counts[status] for status in ("fuzzy", "current"))
    if fuzzy and overlap * 4 >= len(fuzzy) and not (overlap < 3 and exact):
        raise FetchError(
            f"状態の絞り込みが効いていない(fuzzy {len(fuzzy)} 件のうち "
            f"{overlap} 件が同じ訳で翻訳済みにもある): {project}")

    # readme では用語集を取らない
    glossary = None if project.endswith("-readme") else find_glossary(project, glossaries)
    return Project(project, po, glossary, counts=counts)


# ---------------------------------------------------------------------------
# 手元のファイルとの比較
# ---------------------------------------------------------------------------

def comparable(name: str, body: bytes) -> bytes:
    """中身の比較用。改行コードと、.po のエントリーの並び順、ヘッダーの日付・生成元の違いを除く。"""
    data = body.replace(b"\r\n", b"\n")
    if not name.endswith(".po"):
        return data
    # 空行区切りのブロックに分ける。先頭はヘッダー。残りは、サイトが返す順番が
    # 取るたびに変わることがあるので並べ替える(同じブロックの個数の違いは残る)
    blocks = [block.strip(b"\n") for block in re.split(rb"\n{2,}", data)]
    head = b"\n".join(
        line for line in blocks[0].split(b"\n")
        if not line.startswith((b'"PO-Revision-Date:', b'"X-Generator:'))
    )
    return b"\n\n".join([head, *sorted(block for block in blocks[1:] if block)])


def is_same(path: Path, site: SiteFile) -> bool:
    return path.exists() and comparable(site.name, path.read_bytes()) == comparable(site.name, site.body)


def local_translations(path: Path) -> list[Entry] | None:
    """手元の .po の、訳のあるエントリー。読めないときは None。"""
    try:
        header, entries = parse_po(path.read_bytes().decode("utf-8-sig"))
    except UnicodeDecodeError:
        return None
    if header is None and not entries and path.stat().st_size:
        return None
    return [(key, strings) for key, strings in entries if any(strings)]


def example(key: Key) -> str:
    return repr(key[1][:60])


def run_git(directory: Path, *args: str) -> str | None:
    """git の出力。git が無い・管理外・エラーのときは None。"""
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        result = subprocess.run(
            [GIT, "--no-optional-locks", *args], cwd=directory, env=env, capture_output=True, check=False)
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", errors="replace")


def git_restorable(path: Path) -> bool | None:
    """上書きしても git で元に戻せるか。git で確かめられないときは None。"""
    listed = run_git(path.parent, "ls-files", "-v", "--", path.name)
    if listed is None:
        return None
    # "H" 以外は、未追跡・ignore(出力なし)、assume-unchanged、skip-worktree、競合中
    if not listed.startswith("H "):
        return False
    status = run_git(path.parent, "status", "--porcelain", "--", path.name)
    if status is None:
        return None
    return not status.strip()


def waiting_entries(project: Project) -> set[Entry]:
    """waiting の (原文, 訳)。どのファイルにも保存しない。1 プロジェクトで 1 回だけ取る。"""
    if project.waiting is None:
        exported = fetch_po(project.name, "waiting")[2]
        entries = set(exported)
        # 翻訳済みが waiting にも同じ訳で並ぶのは、絞り込みが効いていないとき。
        # 別の訳が waiting にあるのは普通なので、原文だけでは比べない。
        # 重なりが 3 件未満で、件数がサイトの表示とぴったり同じなら、偶然の一致とみなす
        current = project.po["current"].entries
        overlap = sum(1 for entry in current if entry in entries)
        exact = len(exported) == project.counts.get("waiting")
        if current and overlap * 2 >= len(current) and not (overlap < 3 and exact):
            raise FetchError(
                f"状態の絞り込みが効いていない(翻訳済み {len(current)} 件のうち "
                f"{overlap} 件が同じ訳で waiting にもある): {project.name} waiting")
        project.waiting = entries
    return project.waiting


def glossary_rows(body: bytes) -> list[tuple[str, ...]]:
    """用語集 CSV の行(全列)。見出し行は除く。"""
    rows = csv.reader(io.StringIO(body.decode("utf-8-sig"), newline=""))
    return [tuple(row) for row in rows if row][1:]


def check_unsaved(project: Project, changed: list[Path]) -> list[Problem]:
    problems: list[Problem] = []
    site = {entry for file in project.po.values() for entry in file.entries}
    for path in changed:
        restorable = git_restorable(path)
        if restorable:
            continue
        if restorable is False:
            problems.append(Problem(
                "unsaved", f"git で元に戻せない(未コミット・未追跡・ignore): {path.name}"))
            continue
        if path.suffix == ".csv":
            try:
                rows = glossary_rows(path.read_bytes())
            except (UnicodeDecodeError, csv.Error):
                problems.append(Problem(
                    "unsaved", f"git で確かめられず、手元の用語集を読めない: {path.name}"))
                continue
            site_rows = set(glossary_rows(project.glossary.body))
            only_local_rows = [row for row in rows if row not in site_rows]
            if only_local_rows:
                problems.append(Problem(
                    "unsaved",
                    f"git で確かめられず、サイトに無い用語集の行が {len(only_local_rows)} 件ある: {path.name}"
                    f"(例: {','.join(only_local_rows[0])[:60]!r})。"
                    "別のフォルダを --dir に指定すれば、手元を残したまま取得できる"))
            continue
        local = local_translations(path)
        if local is None:
            problems.append(Problem(
                "unsaved", f"git で確かめられず、手元のファイルを .po として読めない: {path.name}"))
            continue
        only_local = [entry for entry in local if entry not in site]
        # fuzzy を直して Import したあとは、手元の -fuzzy.po に残る古い訳がサイトのどこにも無い。
        # 原文が翻訳済みにあるものは除く(-untranslated.po と -translated.po は除かない)
        if path.name == project.po["fuzzy"].name:
            translated = {key for key, _strings in project.po["current"].entries}
            only_local = [entry for entry in only_local if entry[0] not in translated]
        # waiting で Import 済みの訳は、保存する .po のどれにも出ないことがある
        if only_local:
            waiting = waiting_entries(project)
            only_local = [entry for entry in only_local if entry not in waiting]
        if only_local:
            problems.append(Problem(
                "unsaved",
                f"git で確かめられず、サイトに無い訳が {len(only_local)} 件ある: {path.name}"
                f"(例: {example(only_local[0][0])})。別のフォルダを --dir に指定すれば、手元を残したまま取得できる"))
    return problems


def check_unimported(project: Project, directory: Path, changed: list[Path]) -> list[Problem]:
    """手元で訳した原文が、サイトの未翻訳か fuzzy に残っていないかを調べる。"""
    remaining: dict[Key, set[tuple[str, ...]]] = {}
    for status in ("untranslated", "fuzzy"):
        for key, strings in project.po[status].entries:
            remaining.setdefault(key, set()).add(strings)
    # 同じ訳が翻訳済みにあれば、Import は済んでいる(写しの訳も同じ)
    translated = set(project.po["current"].entries)

    fuzzy_path = directory / project.po["fuzzy"].name
    targets = [
        (path, False) for path in (directory / project.po["untranslated"].name, fuzzy_path) if path in changed
    ]
    # fuzzy の写し(apply_translations.py --blank)は書き換えないが、-fuzzy.po を書き換えるときは調べる。
    # 古い訳をそのまま採用したものも数えるので、サイトと同じ内容でも含める
    blank = fuzzy_path.with_name(f"{fuzzy_path.stem}-blank.po")
    if blank.exists() and not is_same(fuzzy_path, project.po["fuzzy"]):
        targets.append((blank, True))

    problems: list[Problem] = []
    suspects: list[tuple[Path, list[Entry]]] = []
    for path, is_blank in targets:
        local = local_translations(path)
        if local is None:
            problems.append(Problem(
                "unimported", f"手元のファイルを .po として読めず、Import 済みか確かめられない: {path.name}"))
            continue
        left = [
            (key, strings) for key, strings in local
            if key in remaining and (is_blank or strings not in remaining[key])
            and (key, strings) not in translated
        ]
        if left:
            suspects.append((path, left))
    if not suspects:
        return problems

    # waiting で Import した訳は、サイトの fuzzy に残ることがある。waiting に同じ訳があるものは除く
    waiting = waiting_entries(project)
    for path, left in suspects:
        left = [entry for entry in left if entry not in waiting]
        if not left:
            continue
        message = f"Import し忘れの疑い {len(left)} 件: {path.name}(例: {example(left[0][0])})"
        if path == fuzzy_path:
            message += "。ほかの人がサイトの fuzzy を直しただけでも当たる"
        message += "。同じ原文に複数の waiting があって自分の訳が見えない場合も当たる"
        problems.append(Problem("unimported", message))
    return problems


def glossary_terms(body: bytes) -> list[str]:
    """用語集 CSV の原語(1 列目)。見出し行は除く。"""
    rows = csv.reader(io.StringIO(body.decode("utf-8-sig"), newline=""))
    return [row[0].strip() for row in rows if row][1:]


def check_local_terms(project: Project, directory: Path, changed: list[Path]) -> list[Problem]:
    if project.glossary is None:
        return []
    path = directory / project.glossary.name
    if path not in changed:
        return []
    try:
        local = glossary_terms(path.read_bytes())
    except (UnicodeDecodeError, csv.Error):
        return [Problem("local-terms", f"手元の用語集を読めず、手元だけの語を確かめられない: {path.name}")]
    site = {term.lower() for term in glossary_terms(project.glossary.body)}
    only_local = [term for term in local if term.lower() not in site]
    if not only_local:
        return []
    return [Problem("local-terms", f"手元だけの語 {len(only_local)} 件: {path.name}({', '.join(only_local)})")]


def find_problems(project: Project, directory: Path) -> list[Problem]:
    # 中身が変わらないファイルは、上書きの対象からも検査からも外す
    changed = [
        directory / file.name for file in project.files()
        if (directory / file.name).exists() and not is_same(directory / file.name, file)
    ]
    return [
        *check_unsaved(project, changed),
        *check_unimported(project, directory, changed),
        *check_local_terms(project, directory, changed),
    ]


# ---------------------------------------------------------------------------
# 書き込み
# ---------------------------------------------------------------------------

def stage(path: Path, body: bytes, temps: list[Path]) -> Path:
    """置き換え先と同じフォルダに一時ファイルを書く。"""
    temp = path.with_name(f".fetch_po-{uuid.uuid4().hex}.tmp")
    temps.append(temp)
    temp.write_bytes(body)
    if os.name != "nt" and path.exists():
        shutil.copymode(path, temp)
    return temp


def remove_temps(temps: list[Path]) -> None:
    for temp in temps:
        try:
            temp.unlink(missing_ok=True)
        except OSError as error:
            print(f"注意: 一時ファイルを消せない: {temp} ({error})", file=sys.stderr)


def restore(replaced: list[tuple[Path, bytes | None]], temps: list[Path]) -> list[str]:
    """置き換えたファイルを元に戻し、戻せなかったファイル名を返す。"""
    unrestored: list[str] = []
    for path, old in reversed(replaced):
        try:
            if old is None:
                path.unlink(missing_ok=True)
            elif path.read_bytes() != old:
                os.replace(stage(path, old, temps), path)
        except OSError:
            unrestored.append(path.name)
    return unrestored


def write_files(directory: Path, writes: list[tuple[Path, bytes]]) -> None:
    """全部を一時ファイルに書いてから置き換える。途中で失敗したら元に戻す。"""
    missing: list[Path] = []
    parent = directory
    # 存在しないドライブではルートまで無いので、ルート(親が自分自身)で抜ける。失敗は mkdir が出す
    while parent != parent.parent and not parent.exists():
        missing.append(parent)
        parent = parent.parent

    temps: list[Path] = []
    replaced: list[tuple[Path, bytes | None]] = []
    try:
        directory.mkdir(parents=True, exist_ok=True)
        staged = [(stage(path, body, temps), path) for path, body in writes]
        for temp, path in staged:
            # 置き換えの直後に中断されても戻せるように、先に記録する
            replaced.append((path, path.read_bytes() if path.exists() else None))
            os.replace(temp, path)
    except BaseException as error:  # KeyboardInterrupt も元に戻す
        unrestored = restore(replaced, temps)
        remove_temps(temps)
        for created in missing:
            try:
                created.rmdir()
            except OSError:
                pass
        raise WriteError(error, unrestored) from error
    finally:
        remove_temps(temps)


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------

def project_name(value: str) -> str:
    name = value.strip("/")
    segments = name.split("/")
    if len(segments) < 2 or not all(
        re.fullmatch(r"[a-z0-9._-]+", segment) and segment not in (".", "..") for segment in segments
    ):
        raise argparse.ArgumentTypeError(
            f"プロジェクトの書き方が違います: {value!r}(例: wp-plugins/{{slug}}/stable)")
    return name


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="translate.wordpress.org から日本語の .po と用語集 CSV を取得する",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "projects", metavar="PROJECT", nargs="+", type=project_name,
        help="例: wp-plugins/{slug}/stable wp-themes/{slug} meta/wordcamp wp/dev")
    parser.add_argument("--dir", type=Path, help="置き場所のフォルダ(--counts 以外では必須)")
    parser.add_argument("--counts", action="store_true", help="状態ごとの件数だけを出す。何も書かない")
    parser.add_argument(
        "--force", nargs="+", action="extend", choices=FORCE_REASONS, default=[], metavar="REASON",
        help=f"挙げた理由({' / '.join(FORCE_REASONS)})は承知で上書きする。PROJECT より後ろに書く")
    return parser


def save(projects: list[Project], directory: Path) -> None:
    writes: list[tuple[Path, bytes]] = []
    report: list[str] = []
    notes: list[str] = []
    for project in projects:
        for file in project.files():
            path = directory / file.name
            if is_same(path, file):
                state = "変更なし"
            else:
                state = "更新" if path.exists() else "新規"
                writes.append((path, file.body))
            report.append(f"{state}\t{file.count} 件\t{file.name}")

        fuzzy = directory / project.po["fuzzy"].name
        blank = fuzzy.with_name(f"{fuzzy.stem}-blank.po")
        if blank.exists() and not is_same(fuzzy, project.po["fuzzy"]):
            notes.append(
                f"注意: {blank.name} が残っている。Import が済んだのを確かめてから消す"
                f"(残っていると、次の --blank が止まる)")
        if project.glossary is None and not project.shared_glossary and not project.name.endswith("-readme"):
            stem = project.po["untranslated"].name[:-len("-untranslated.po")]
            stems = [stem]
            if other_side(project.name):
                # もう片方から取った用語集が残っていることがある
                stems.append(re.sub(
                    r"-(stable|dev)-ja$", lambda m: "-dev-ja" if m[1] == "stable" else "-stable-ja", stem))
            for name in (f"{s}-glossary.csv" for s in stems):
                if (directory / name).exists():
                    notes.append(f"注意: サイトに用語集が無い。手元の {name} は残している")

    if writes:
        write_files(directory, writes)
    # stable と dev を両方指定したときは、同じ知らせが 2 回出るので 1 回にする
    print("\n".join(report + list(dict.fromkeys(notes))))


def run(args: argparse.Namespace, current: list[str]) -> int:
    """current は、失敗の案内に出すために、処理中のプロジェクトを入れておく場所。"""
    names = list(dict.fromkeys(args.projects))
    if args.counts:
        for name in names:
            current[:] = [name]
            print(f"{name}: {format_counts(site_counts(name))}")
        return 0

    projects: list[Project] = []
    saved_names: set[str] = set()
    glossaries: dict[str, SiteFile | None] = {}
    for name in names:
        current[:] = [name]
        project = download_project(name, glossaries)
        # stable と dev が同じ用語集になるときは、先のプロジェクトの側だけで扱う
        if project.glossary and any(p.glossary is project.glossary for p in projects):
            project.glossary = None
            project.shared_glossary = True
        for file in project.files():
            if file.name.lower() in saved_names:
                raise FetchError(f"違うプロジェクトの保存名がぶつかった: {file.name}")
            saved_names.add(file.name.lower())
        projects.append(project)

    problems: list[Problem] = []
    for project in projects:
        current[:] = [project.name]
        problems += find_problems(project, args.dir)
    for problem in problems:
        forced = "(--force で承知済み)" if problem.reason in args.force else ""
        print(f"[{problem.reason}] {problem.message}{forced}")
    blocking = sorted({p.reason for p in problems if p.reason not in args.force})
    if blocking:
        print(
            "停止: 手元のファイルは変えていない。何が失われるかを確かめて、上書きしてよければ "
            f"--force {' '.join(blocking)} を付けて実行し直す")
        return 3

    save(projects, args.dir)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.counts and args.dir is None:
        parser.error("--dir を指定してください(件数だけを見るときは --counts)")

    current: list[str] = []
    try:
        return run(args, current)
    except WriteError as error:
        print(f"失敗: 書き込めない ({error})", file=sys.stderr)
        if error.unrestored:
            print(f"戻せなかったファイル: {', '.join(error.unrestored)}", file=sys.stderr)
        else:
            print("手元のファイルは変えていない", file=sys.stderr)
    except (FetchError, OSError) as error:
        print(f"失敗: {error}\n手元のファイルは変えていない", file=sys.stderr)
        for name in current:
            print(
                f"翻訳ページ: {page_url(name)}\n"
                "手で落とす手順: references/contribution-workflow.md の「1.8」",
                file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
