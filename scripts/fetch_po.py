#!/usr/bin/env python3
"""translate.wordpress.org から日本語の .po と Project Glossary の CSV を取得して、フォルダに置く。

ログインは使わない。Import(アップロード)はしない。

使い方:
    python /path/to/fetch_po.py wp-plugins/{slug}/stable wp-plugins/{slug}/stable-readme --dir "path/to/folder"
    python /path/to/fetch_po.py wp-plugins/{slug}/stable --dir "path/to/check-folder" --waiting
    python /path/to/fetch_po.py wp-plugins/{slug}/stable --counts

プロジェクトは https://translate.wordpress.org/projects/ に続く部分で指定する
(wp-themes/{slug}、meta/wordcamp、wp/dev など)。

保存するファイル(名前の前半はサイトが返したもの):
    *-untranslated.po / *-fuzzy.po / *-translated.po    状態ごとの .po
    *-glossary.csv                                      Project Glossary(あるプロジェクトだけ。-readme では取らない)
    *-waiting.po                                        --waiting を付けたときだけ。Import した訳がサイトに
                                                        入ったかを手元と見比べる用(changesrequested は取らない)

--waiting の .po を手元と見比べるときは、手元とは別のフォルダを --dir に指定する。同じフォルダだと、手元の
-untranslated.po などがサイトの内容に置き換わり、見比べる相手が無くなる(コミット済みなら git には残る)。
--waiting なしで取り直すと、前に保存した *-waiting.po は古いまま残る。

注意だけを出して続けるもの(注意を出しても止めず、終了コードは変えない):
    ・-translated.po を更新するとき、同じ原文で手元とサイトの訳が違う
    ・-fuzzy.po を更新するとき、git で確かめられず、原文が翻訳済みにある手元だけの訳がある
      (置き換えるので、-fuzzy.po を直接直していた訳は残らない)
    ・今回取った側と違う名前の用語集(stable / dev)が手元に残っている

プラグインの用語集は stable と dev のどちらにあるか決まっていないので、指定した側に無ければ
もう片方から取る(ファイル名はサイトが返したもの)。

全部の取得と確認が済んでから、まとめて置き換える。中身が変わらないファイル(改行コード、
エントリーの並び順、ヘッダーの PO-Revision-Date / X-Generator だけの違いを含む)は書き換えない。

上書きすると困るものがあるときは止まる。名前を --force に挙げたものだけは、承知のうえで上書きする:
    unsaved      git で元に戻せない(未コミット・未追跡・ignore)。git で確かめられないときは、
                 手元の訳のうち、今回取った .po にも waiting にも同じ訳が無いものがあるとき、
                 手元の用語集に、サイトに同じ行が無いものがあるとき
                 (手元の -fuzzy.po は、原文が翻訳済みにあるものを除く。除いた訳は「注意」で知らせる)
    unimported   Import し忘れの疑い(手元で訳した原文が、サイトでは未翻訳か fuzzy のまま。
                 同じ訳が翻訳済みか waiting にあるものは除く。サイトで却下された訳でも当たる)
    local-terms  手元の用語集にだけある原語がある

HTTP 429(アクセスが多すぎる)のときだけ、待ってから同じ URL を 2 回までやり直す。待つ時間は
Retry-After の秒数、無ければ 30 秒。60 秒を超える指定なら待たずに失敗にする。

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
RETRY_LIMIT = 2              # 429 のときに、1 つの URL をやり直す回数
RETRY_DEFAULT_SECONDS = 30   # Retry-After が無いときの待ち時間
RETRY_AFTER_MAX = 60         # これより長く待てと言われたら、待たずに失敗にする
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
# 用語集 CSV の見出しの先頭 4 列(2 列目はロケール)
GLOSSARY_HEADER = ("en", "ja", "pos", "description")

# (msgctxt, msgid, msgid_plural)
Key = tuple[str, str, str]
Entry = tuple[Key, tuple[str, ...]]


class FetchError(Exception):
    """取得または確認に失敗した。"""


class NotGlossary(csv.Error):
    """1 行目が用語集の見出しではない。"""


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
    waiting: SiteFile | None = None    # --waiting か、必要になったときだけ waiting_file() が取る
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
    """(本文, Content-Disposition のファイル名) を返す。allow_404 のときの 404 は None。

    429(アクセスが多すぎる)のときだけ、待ってから同じ URL を RETRY_LIMIT 回までやり直す。
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    retries = 0
    while True:
        time.sleep(WAIT_SECONDS)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return response.read(), response.headers.get_filename() or ""
        except urllib.error.HTTPError as error:
            if allow_404 and error.code == 404:
                return None
            message = f"HTTP {error.code}: {url}"
            if error.code != 429:
                raise FetchError(message) from error
            seconds = retry_after(error.headers.get("Retry-After"))
            if seconds > RETRY_AFTER_MAX:
                raise FetchError(
                    f"{message}\nアクセスが多すぎるため断られた。サイトは {seconds} 秒待つように指定している。"
                    "少し時間をおいてから実行し直す") from error
            if retries >= RETRY_LIMIT:
                raise FetchError(
                    f"{message}\nアクセスが多すぎるため断られた。少し時間をおいてから実行し直す") from error
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise FetchError(f"接続できないか、応答が途中で切れた ({error}): {url}") from error
        retries += 1
        print(f"アクセスが多すぎるため断られた。{seconds} 秒待ってやり直す", flush=True)
        pause(seconds)


def retry_after(value: str | None) -> int:
    """Retry-After の秒数。無い、または秒数の形でない(日付・負の値など)ときは既定値。"""
    value = (value or "").strip()
    return int(value) if re.fullmatch(r"[0-9]+", value) else RETRY_DEFAULT_SECONDS


def pause(seconds: int) -> None:
    """やり直す前の待ち(テストで差し替える)。"""
    time.sleep(seconds)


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

def parse_po(text: str) -> tuple[str | None, list[Entry], int | None]:
    """(ヘッダーの msgstr, エントリー, 壊れている最初の行の番号) を返す。廃止エントリー(#~)は除く。

    ヘッダーは先頭のエントリーだけで、無ければ None。壊れている行は、次のどれか。無ければ None。
    訳(msgstr)を、原文と結びつかないまま黙って捨てないためのもの。
        ・msgid の無い msgstr、msgstr の無い msgid、同じエントリーで重なる msgctxt / msgid
        ・msgstr の並びが合わない(単数は msgstr が 1 つ、複数形は msgstr[0] から順)
        ・先頭でないのに msgid が空で訳がある(msgctxt があるものは、先頭でも)
    """
    lines = po_chunk.vp.split_po_lines(text)
    header: str | None = None
    entries: list[Entry] = []
    broken: int | None = None
    fields: dict[str, str] = {}
    strings: list[str] = []
    numbers: list[int] = []  # msgstr の行番号
    start = 0  # エントリーの最初のフィールドの行番号
    repeated: int | None = None
    first = True

    def flush() -> None:
        nonlocal header, broken, fields, strings, numbers, repeated, first
        if not fields and not strings:
            return
        problem = repeated
        if "msgid" not in fields or not strings:
            problem = problem or (numbers[0] if numbers else start)
        else:
            plural = "msgid_plural" in fields
            expected = [f"msgstr[{i}]" for i in range(len(strings))] if plural else ["msgstr"]
            labels = [lines[number - 1].split()[0] for number in numbers]
            if labels != expected:
                wrong = next(i for i, label in enumerate(labels) if expected[i:i + 1] != [label])
                problem = problem or numbers[wrong]
            if fields["msgid"]:
                key = (fields.get("msgctxt", ""), fields["msgid"], fields.get("msgid_plural", ""))
                entries.append((key, tuple(strings)))
            elif first and "msgctxt" not in fields and not plural:
                header = strings[0]
            elif any(strings):
                problem = problem or numbers[0]
        broken = broken or problem
        fields, strings, numbers, repeated, first = {}, [], [], None, False

    for number, kind, value in po_chunk.po_fields(text):
        # 空行が無くても、msgstr のあとのコメント・msgctxt・msgid は次のエントリー
        if kind == "blank" or (strings and kind in ("comment", "msgctxt", "msgid")):
            flush()
        if kind in ("blank", "comment"):
            continue
        if not fields and not strings:
            start = number
        if kind == "msgstr":
            strings.append(value)
            numbers.append(number)
        else:
            if kind in fields:
                repeated = repeated or number
            fields[kind] = value
    flush()
    return header, entries, broken


def site_entries(body: bytes, label: str) -> list[Entry]:
    """サイトから取った内容が .po であることを確かめて、エントリーを返す。"""
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise FetchError(f"UTF-8 で読めない内容が返った: {label}") from error
    header, entries, _broken = parse_po(text)
    if header is None or "Content-Type: text/plain" not in header:
        raise FetchError(f".po ではない内容が返った: {label}")
    # po_fields() は読めない行を飛ばすので、後ろにエラー文が付いた応答などは件数の確認を通ってしまう
    number = unreadable_line(text)
    if number is not None:
        raise FetchError(f".po として読めない行がある({number} 行目): {label}")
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
    try:
        if not body:
            raise NotGlossary("空")
        terms = glossary_terms(body)
    except NotGlossary as error:
        raise FetchError(f"用語集の CSV ではない内容が返った: {project}") from error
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


def download_project(
    project: str, glossaries: dict[str, SiteFile | None], save_waiting: bool = False
) -> Project:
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
    result = Project(project, po, glossary, counts=counts)
    if save_waiting:
        if "waiting" not in counts:
            raise FetchError(f"翻訳ページから {LABELS['waiting']} の件数を読めない: {project}")
        file = waiting_file(result)
        check_count(f"{project} waiting", file.count, counts["waiting"])
        result.po["waiting"] = file
    return result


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


def unreadable_line(text: str) -> int | None:
    """.po の構文として読めない最初の行の番号。無ければ None。

    po_fields() はそうした行を読み飛ばすので、閉じ引用符の無い訳などが「訳なし」になる。
    行の分け方と判定は、po_fields() と同じものを使う。
    行がどれも読めるときは、エントリーの組み立てで壊れている行(parse_po())を返す。
    読めない行を先に返すのは、その行が飛ばされた結果、手前の行が壊れて見えることがあるため。
    """
    in_field = False  # 継続行を続けられるか
    for number, raw in enumerate(po_chunk.vp.split_po_lines(text), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            in_field = False
        elif po_chunk.FIELD_RE.match(line):
            in_field = True
        elif not (in_field and po_chunk.CONT_RE.match(line)):
            return number
    return parse_po(text)[2]


def local_translations(path: Path) -> list[Entry] | None:
    """手元の .po の、訳のあるエントリー。読めないときは None。"""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if unreadable_line(text) is not None:
        return None
    header, entries, _broken = parse_po(text)
    if header is None and not entries and path.stat().st_size:
        return None
    return [(key, strings) for key, strings in entries if any(strings)]


def line_hint(path: Path) -> str:
    """停止のメッセージに足す、最初に読めなかった行。分からなければ空。"""
    try:
        number = unreadable_line(path.read_bytes().decode("utf-8-sig"))
    except UnicodeDecodeError:
        return ""
    return "" if number is None else f"({number} 行目)"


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


def waiting_file(project: Project) -> SiteFile:
    """waiting の .po。1 プロジェクトで 1 回だけ取る。保存するのは --waiting のときだけ。"""
    if project.waiting is None:
        name, body, exported = fetch_po(project.name, "waiting")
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
        project.waiting = SiteFile(f"{name[:-len('.po')]}-waiting.po", body, len(exported), exported)
    return project.waiting


def waiting_entries(project: Project) -> set[Entry]:
    """waiting の (原文, 訳)。"""
    return set(waiting_file(project).entries)


def glossary_rows(body: bytes) -> list[tuple[str, ...]]:
    """用語集 CSV の行(4 列まで)。見出し行は除く。空のファイルは 0 行。

    行や語を黙って捨てないために、次は読めないものとする(csv.Error。手元とサイトの両方で使う)。
        ・1 行目が CSV として読めないか、先頭 4 列が見出しと違う(NotGlossary)
        ・見出しの行に語が続く
        ・閉じていない引用符(後ろの行が 1 つのセルに飲み込まれる)
        ・5 列目より後ろに中身がある(改行が抜けて 2 語が 1 行になったもの)
    """
    text = body.decode("utf-8-sig")
    if not text:
        return []
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    # 1 行目だけを先に読む。全体を先に読むと、引用符を含む HTML などが「CSV ではない」にならない
    try:
        header = next(reader)
    except csv.Error as error:
        raise NotGlossary("見出しの行を読めない") from error
    if tuple(header[:4]) != GLOSSARY_HEADER:
        raise NotGlossary("見出しの行が無い")

    rows = [header, *(row for row in reader if row)]
    if any(any(row[4:]) for row in rows):
        raise csv.Error("列が多い行がある")
    return [tuple(row[:4]) for row in rows[1:]]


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
                "unsaved",
                f"git で確かめられず、手元のファイルを .po として読めない: {path.name}{line_hint(path)}"))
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
                "unimported",
                f"手元のファイルを .po として読めず、Import 済みか確かめられない: {path.name}{line_hint(path)}"))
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
        message += (
            "。サイトで却下された訳でも当たる(却下されると未翻訳に戻る)。"
            "もう一度 Import する前に、却下の理由を確かめる")
        problems.append(Problem("unimported", message))
    return problems


def glossary_terms(body: bytes) -> list[str]:
    """用語集 CSV の原語(1 列目)。見出し行は除く。"""
    return [row[0].strip() for row in glossary_rows(body)]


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
        "--waiting", action="store_true",
        help="waiting の .po も *-waiting.po として保存する(手元と見比べるときは、別のフォルダを --dir に指定する)")
    parser.add_argument(
        "--force", nargs="+", action="extend", choices=FORCE_REASONS, default=[], metavar="REASON",
        help=f"挙げた理由({' / '.join(FORCE_REASONS)})は承知で上書きする。PROJECT より後ろに書く")
    return parser


def translated_difference_note(project: Project, directory: Path) -> str | None:
    """-translated.po を更新するとき、同じ原文で手元と違う訳があれば知らせる。書き込む前に呼ぶ。"""
    file = project.po["current"]
    path = directory / file.name
    if not path.exists() or is_same(path, file):
        return None
    local = local_translations(path)
    if local is None:
        message = f"注意: {path.name} に読めない行がある{line_hint(path)}ので、サイトとの訳の違いは比べていない"
    else:
        site: dict[Key, set[tuple[str, ...]]] = {}
        for key, strings in file.entries:
            site.setdefault(key, set()).add(strings)
        # waiting は、知らせのためには取りにいかない
        waiting = waiting_entries(project) if project.waiting else set()
        differ = [
            key for key, strings in local
            if key in site and strings not in site[key] and (key, strings) not in waiting
        ]
        if not differ:
            return None
        causes = "手元で直して Import し忘れた、ほかの人がサイトで直した"
        if not project.waiting:
            causes += "、Import 済みで承認待ち(waiting)"
        message = (
            f"注意: 同じ原文で手元とサイトの訳が違うものが {len(differ)} 件あった: {path.name}"
            f"(例: {example(differ[0])})。サイトの内容に置き換えた。原因は、{causes}のどれかがありえる")
        if not project.waiting:
            message += "。次からは --waiting を付けると承認待ちを除いて数える。もう一度 Import する前に確かめる"
    if git_restorable(path):
        message += "。上書き前の内容は git で見られる"
    return message


def fuzzy_dropped_note(project: Project, directory: Path) -> str | None:
    """-fuzzy.po を更新するとき、check_unsaved() が数えずに除いた訳を知らせる。書き込む前に呼ぶ。"""
    file = project.po["fuzzy"]
    path = directory / file.name
    if not path.exists() or is_same(path, file) or git_restorable(path) is not None:
        return None
    local = local_translations(path)
    if local is None:
        return f"注意: {path.name} に読めない行がある{line_hint(path)}ので、上書きで消える訳は比べていない"
    site = {entry for po_file in project.po.values() for entry in po_file.entries}
    translated = {key for key, _strings in project.po["current"].entries}
    # waiting は、知らせのためには取りにいかない
    waiting = waiting_entries(project) if project.waiting else set()
    dropped = [
        (key, strings) for key, strings in local
        if key in translated and (key, strings) not in site and (key, strings) not in waiting
    ]
    if not dropped:
        return None
    return (
        f"注意: 手元にだけある訳で、原文がサイトの翻訳済みにあるものが {len(dropped)} 件あった: {path.name}"
        f"(例: {example(dropped[0][0])})。サイトの内容に置き換えた。写し({path.stem}-blank.po)で直したのなら、"
        "残っていたのは古い訳だけで、失うものは無い。このファイルを直接直していたのなら、その訳は残っていない")


def stale_glossary_notes(directory: Path, glossaries: dict[str, SiteFile | None]) -> list[str]:
    """今回取った側と違う名前の用語集(プラグインの stable / dev)が手元に残っていれば知らせる。"""
    notes: list[str] = []
    for source, file in glossaries.items():
        other = other_side(source)
        # 両方を取ったときは、どちらもサイトにある
        if file is None or other is None or glossaries.get(other):
            continue
        name = re.sub(
            r"-(stable|dev)-ja-glossary\.csv$",
            lambda m: f"-{'dev' if m[1] == 'stable' else 'stable'}-ja-glossary.csv", file.name)
        if name == file.name or not (directory / name).exists():
            continue
        head = f"注意: 手元の {name} は、今回取った {file.name} とは違う名前の用語集"
        read_all = "po_chunk.py は同じフォルダの *-glossary.csv を全部読むので"
        if other in glossaries:
            notes.append(
                f"{head}で、サイトには無い。{read_all}、残しておくと古い訳語が下訳に混ざる。"
                "手元だけの語が無いかを確かめ、ユーザーに確かめてから、消すか別の場所に移す")
        else:
            notes.append(
                f"{head}。サイトにあるかは確かめていないので、古いかもしれない。"
                f"{read_all}、古ければその訳語が下訳に混ざる。{other} も指定して取ると、サイトにあるか分かる")
    return notes


def save(projects: list[Project], directory: Path, glossaries: dict[str, SiteFile | None]) -> None:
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

        for note in (translated_difference_note(project, directory), fuzzy_dropped_note(project, directory)):
            if note:
                notes.append(note)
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

    notes += stale_glossary_notes(directory, glossaries)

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
        project = download_project(name, glossaries, args.waiting)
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

    save(projects, args.dir, glossaries)
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)
    if args.counts and args.waiting:
        parser.error("--counts と --waiting は一緒に指定できません(件数は --counts だけで出ます)")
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
