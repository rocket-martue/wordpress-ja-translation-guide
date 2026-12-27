#!/usr/bin/env python3
"""
.po ファイルに日本語訳をバッチ書き込みするスクリプト。

モデルには「インデックス番号 → 訳文」のペアだけを渡させ、
生の .po 構文への str_replace を不要にする。

重要(インデックスの再採番):
    インデックスは呼び出しごとに「その時点で未翻訳のエントリー」を 0 から
    振り直す。書き込むたびに未翻訳リストが縮んで後続の番号が繰り上がるため、
    各バッチの JSON を作る直前に必ず --list を取り直すこと。
    古いインデックスのまま適用する事故は、JSON に msgid を添える
    オブジェクト形式(推奨)を使えば検出・自動補正できる。

使い方:
    # 未翻訳エントリーを一覧表示(翻訳前に確認)
    python /path/to/apply_translations.py path/to/ja.po --list
    python /path/to/apply_translations.py path/to/ja.po --list --start 20 --count 20

    # 翻訳を書き込む(JSON ファイルまたはインライン JSON 文字列)
    python /path/to/apply_translations.py path/to/ja.po translations.json
    python /path/to/apply_translations.py path/to/ja.po '{"0": "訳文A", "1": "訳文B"}'

    # fuzzy を直す: 訳を空にした写し(x-fuzzy-blank.po)を同じディレクトリに作る
    python /path/to/apply_translations.py path/to/x-fuzzy.po --blank

    --list の msgid / msgid_plural は先頭 120 文字まで。切れたものには、引用符の外に
    …(全 N 文字) が付く。.po で全文を読んでから訳し、JSON の "msgid" にも全文を入れる
    (切れたままだと照合できず、書き込まれない。旧形式は照合が無いので、途中までの原文で
    訳しても書き込まれる)。

    JSON の値は2形式:
      推奨:   {"0": {"msgid": "Original text", "msgstr": "訳文"}}
              インデックス位置の msgid と照合し、ズレていれば msgid で
              書き込み先を再解決する(一意に決まらなければエラーで停止)
      旧形式: {"0": "訳文"}
              照合なし。インデックスがズレていても検出できない

書き込み時の安全チェック:
    - msgid 照合(オブジェクト形式のみ): インデックスのズレを検出・補正する
    - プレースホルダー照合: msgid (複数形は msgid_plural) と訳文の
      プレースホルダー(%s, %1$s など)が一致しないエントリーは書き込まない

複数形エントリー (msgid_plural):
    --list に (plural) マーク付きで表示される。書き込むと、存在する
    すべての msgstr[N] 行に同じ訳文が入る(日本語は単数/複数を区別しないため)。

--blank:
    GlotPress で状態を fuzzy に絞ってエクスポートした .po (#, fuzzy フラグが
    付かず、訳が入っている)を直すためのもの。全エントリーの msgstr を空にした
    写しを {元の名前}-blank.po に作り、--list → apply のループに載せられるように
    する。元のファイルは変えない。出力先は選べず、既にあれば上書きしない。
    翻訳エントリーが 0 件なら、写しを作らずに終了コード 0。
    受け付けるのはファイル名が -fuzzy.po で終わるものだけ(大文字小文字は
    問わない。翻訳済みの .po を渡すと、正しい訳まで空になるため)。
    #, fuzzy の付いたエントリーがあるファイルでは作らない(翻訳済みが混ざった
    .po だと、正しい訳まで空になるため)。
    --list / --start / --count / TRANSLATIONS とは同時に指定できない。

終了コード:
    0 = 成功(すべて書き込み)。--help / -h によるヘルプ表示も 0
    2 = 引数エラー / ファイルエラー / 一部または全部のエントリーが書き込めず
        (引数を1つも渡さなかった場合もヘルプを表示して 2)

制限事項:
    - fuzzy エントリーは未翻訳とみなさない
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path


# ---------------------------------------------------------------------------
# データモデル
# ---------------------------------------------------------------------------

@dataclass
class _Entry:
    """未翻訳エントリー 1件の内部表現。"""
    index: int           # 未翻訳エントリー内の 0 始まり連番
    msgid: str           # 原文
    msgid_plural: str    # 複数形の原文("" なら単数形エントリー)
    location: str        # #: コメント(表示用)
    # 書き込み先: (行番号1始まり, 複数形インデックス N または None) のリスト
    # 単数形は [(msgstr行, None)]、複数形は [(msgstr[0]行, 0), (msgstr[1]行, 1), ...]
    msgstr_linenos: list[tuple[int, int | None]]


# ---------------------------------------------------------------------------
# ユーティリティ
# ---------------------------------------------------------------------------

_UNESCAPE_MAP: dict[str, str] = {
    '"': '"', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\', '0': '\0',
}


def _unescape(s: str) -> str:
    result: list[str] = []
    i = 0
    while i < len(s):
        if s[i] == '\\' and i + 1 < len(s):
            result.append(_UNESCAPE_MAP.get(s[i + 1], s[i + 1]))
            i += 2
        else:
            result.append(s[i])
            i += 1
    return ''.join(result)


def _escape(s: str) -> str:
    """msgstr に書き込む値を .po エスケープする。"""
    return (
        s
        .replace('\\', '\\\\')
        .replace('"', '\\"')
        .replace('\n', '\\n')
        .replace('\t', '\\t')
        .replace('\r', '\\r')
    )


# %s %d %1$s %2$d など。%% はエスケープ済みリテラルなので除外
# (validate_po.py の _PH_RE と同じ定義を使うこと)
_PH_RE = re.compile(r'%%|(%(?:\d+\$)?[-+ 0]*\d*(?:\.\d+)?[sdifu])')


def _extract_placeholders(s: str) -> list[str]:
    """文字列からプレースホルダーを抽出する。%% は除外。ソート済みリストを返す。"""
    return sorted(m for m in _PH_RE.findall(s) if m)


_PH_NUMBERED_RE = re.compile(r'%\d+\$')
_PH_NUM_CAPTURE_RE = re.compile(r'%(\d+)\$')
_PH_STRIP_NUM_RE   = re.compile(r'\d+\$')   # %1$02d → %02d


def _strip_num(ph: str) -> str:
    """番号部分(%N$)を除去する。%1$02d → %02d"""
    return _PH_STRIP_NUM_RE.sub('', ph, count=1)


def _check_placeholders(expected: list[str], actual: list[str]) -> str | None:
    """
    プレースホルダー照合。不一致があればエラーメッセージを返す。

    ステップ 1: 番号部分(%N$)を除去したプレースホルダー文字列の multiset が一致するか（必須）
      - 幅・精度・フラグを含む: %02d → %d の変更も検出
      - %1$02d と %02d は同じものとして比較
    ステップ 2: expected に番号付きあり → Counter(番号・幅/精度/型込み)で完全一致
    ステップ 3: expected が全て番号なし、actual が全て番号付き →
      番号が 1..N の連番・重複なしであれば許容(語順変更のため)
    """
    from collections import Counter

    # ステップ 1: 番号除去後の multiset 一致（幅・精度・型を含む）
    if Counter(_strip_num(p) for p in expected) != Counter(_strip_num(p) for p in actual):
        return f"期待値: {expected} / 訳文: {actual}"

    expected_has_numbered = any(_PH_NUMBERED_RE.match(p) for p in expected)
    actual_has_numbered   = any(_PH_NUMBERED_RE.match(p) for p in actual)

    if expected_has_numbered:
        # ステップ 2: expected に番号付きあり → actual も完全一致(番号+幅/精度/型)
        if Counter(expected) != Counter(actual):
            return (
                f"番号付きプレースホルダーの番号または幅/精度/型が一致しません\n"
                f"       期待値: {expected} / 訳文: {actual}"
            )
    elif actual_has_numbered:
        # ステップ 3: 番号なし → 番号付きの変換: 混在は NG
        if any(not _PH_NUMBERED_RE.match(p) for p in actual):
            return (
                f"番号付きと番号なしのプレースホルダーが混在しています\n"
                f"       期待値: {expected} / 訳文: {actual}"
            )
        # 番号が 1..N の連番で重複なし
        nums = [int(_PH_NUM_CAPTURE_RE.match(p).group(1)) for p in actual]  # type: ignore[union-attr]
        if sorted(nums) != list(range(1, len(nums) + 1)):
            return (
                f"番号付きプレースホルダーの番号が 1..N の連番ではありません (重複または欠番)\n"
                f"       期待値: {expected} / 訳文: {actual}"
            )

    return None


# ---------------------------------------------------------------------------
# パーサー(未翻訳エントリーと msgstr 行番号を抽出)
# ---------------------------------------------------------------------------

def _find_untranslated(lines: list[str]) -> list[_Entry]:
    """
    .po ファイルの行リストを解析し、未翻訳エントリーを返す。

    - ヘッダーエントリー (msgid が空文字列) は除外
    - fuzzy エントリーは除外
    - obsolete エントリー (#~) は除外
    - 複数形エントリー (msgid_plural あり) は msgstr[0] が空なら未翻訳として含める
    """
    entries: list[_Entry] = []

    # 現在処理中のエントリー情報
    msgid = ""
    msgid_plural = ""
    location = ""
    is_fuzzy = False
    msgstr = ""
    msgstr_lineno = 0
    msgstr_plural: dict[int, str] = {}          # {N: 値}
    msgstr_plural_linenos: dict[int, int] = {}  # {N: 行番号}
    field = ""  # 現在蓄積中のフィールド名

    def flush() -> None:
        nonlocal msgid, msgid_plural, location, is_fuzzy
        nonlocal msgstr, msgstr_lineno, msgstr_plural, msgstr_plural_linenos, field
        if msgid and not is_fuzzy:
            if msgid_plural:
                # 複数形: msgstr[0] 行が存在し、かつ空なら未翻訳
                if 0 in msgstr_plural_linenos and not msgstr_plural.get(0, ""):
                    entries.append(_Entry(
                        index=len(entries),
                        msgid=msgid,
                        msgid_plural=msgid_plural,
                        location=location,
                        msgstr_linenos=[
                            (lineno, n)
                            for n, lineno in sorted(msgstr_plural_linenos.items())
                        ],
                    ))
            elif not msgstr and msgstr_lineno:
                entries.append(_Entry(
                    index=len(entries),
                    msgid=msgid,
                    msgid_plural="",
                    location=location,
                    msgstr_linenos=[(msgstr_lineno, None)],
                ))
        msgid = ""
        msgid_plural = ""
        location = ""
        is_fuzzy = False
        msgstr = ""
        msgstr_lineno = 0
        msgstr_plural = {}
        msgstr_plural_linenos = {}
        field = ""

    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()

        if not line:
            flush()
            continue

        if line.startswith('#~'):
            field = ""
            continue

        if line.startswith('#,') and 'fuzzy' in line:
            is_fuzzy = True
            field = ""
            continue

        if line.startswith('#:'):
            loc = line[2:].strip()
            location = f"{location} {loc}".strip() if location else loc
            field = ""
            continue

        if line.startswith('#'):
            field = ""
            continue

        m = re.match(r'^msgid_plural\s+"(.*)"$', line)
        if m:
            msgid_plural = _unescape(m.group(1))
            field = "msgid_plural"
            continue

        m = re.match(r'^msgstr\[(\d+)\]\s+"(.*)"$', line)
        if m:
            n = int(m.group(1))
            msgstr_plural[n] = _unescape(m.group(2))
            msgstr_plural_linenos[n] = lineno
            field = f"msgstr_plural_{n}"
            continue

        m = re.match(r'^msgid\s+"(.*)"$', line)
        if m:
            if msgid:
                flush()
            msgid = _unescape(m.group(1))
            field = "msgid"
            continue

        m = re.match(r'^msgstr\s+"(.*)"$', line)
        if m:
            msgstr = _unescape(m.group(1))
            msgstr_lineno = lineno
            field = "msgstr"
            continue

        m = re.match(r'^"(.*)"$', line)
        if m:
            val = _unescape(m.group(1))
            if field == "msgid":
                msgid += val
            elif field == "msgid_plural":
                msgid_plural += val
            elif field == "msgstr":
                msgstr += val
            elif field.startswith("msgstr_plural_"):
                n = int(field.rsplit("_", 1)[1])
                msgstr_plural[n] = msgstr_plural.get(n, "") + val
            continue

    flush()
    return entries


# ---------------------------------------------------------------------------
# コマンド: --list
# ---------------------------------------------------------------------------

_PREVIEW_CHARS = 120


def _preview(text: str) -> str:
    """--list に出す原文。長いものは先頭だけにして、切れた印を引用符の外に付ける。"""
    head = text[:_PREVIEW_CHARS].replace('\n', '\\n')
    mark = f"…(全 {len(text)} 文字)" if len(text) > _PREVIEW_CHARS else ""
    return f'"{head}"{mark}'


def cmd_list(po_path: Path, start: int, count: int | None) -> int:
    try:
        lines = _read_lines(po_path)
    except OSError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        return 2

    entries = _find_untranslated(lines)
    total = len(entries)

    # --count / --start の検証
    if count is not None and count <= 0:
        print(f"[ERROR] --count は 1 以上の整数を指定してください: {count}", file=sys.stderr)
        return 2

    if start < 0:
        print(f"[ERROR] --start に負数は指定できません: {start}", file=sys.stderr)
        return 2

    if total == 0:
        print(f"未翻訳エントリーなし: {po_path}")
        return 0

    if start >= total:
        print(
            f"[ERROR] --start {start} は範囲外です"
            f"(未翻訳エントリーは {total} 件: 0–{total - 1})",
            file=sys.stderr,
        )
        return 2

    end = total if count is None else min(start + count, total)
    shown = entries[start:end]

    print(f"未翻訳エントリー: 全 {total} 件 / 表示 [{start}–{end - 1}]")
    print()
    for e in shown:
        plural_mark = " (plural)" if e.msgid_plural else ""
        loc_str = f"  ({e.location})" if e.location else ""
        print(f"[{e.index:3d}]{plural_mark}{loc_str}")
        print(f"      msgid: {_preview(e.msgid)}")
        if e.msgid_plural:
            print(f"      msgid_plural: {_preview(e.msgid_plural)}")

    return 0


# ---------------------------------------------------------------------------
# コマンド: apply
# ---------------------------------------------------------------------------

def cmd_apply(po_path: Path, translations_arg: str) -> int:
    # translations の読み込み(ファイルパスかインライン JSON か判定)
    try:
        translations = _load_translations(translations_arg)
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print(f"[ERROR] translations の読み込みに失敗しました: {e}", file=sys.stderr)
        return 2

    if not translations:
        print("[ERROR] 翻訳データが空です", file=sys.stderr)
        return 2

    # .po ファイルの読み込み
    try:
        lines = _read_lines(po_path)
    except OSError as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        return 2

    entries = _find_untranslated(lines)
    total = len(entries)

    if total == 0:
        print("未翻訳エントリーなし。書き込む内容がありません。")
        return 0

    # 書き込み先の解決と安全チェック
    writes: dict[int, str] = {}    # {行番号(1始まり): 置換後の行}
    claimed: dict[int, str] = {}   # {エントリー先頭行番号: JSONキー} 重複書き込み検出用
    warns: list[str] = []
    errors: list[str] = []
    written_count = 0

    for idx_str, (expected_msgid, msgstr) in translations.items():
        try:
            idx = int(idx_str)
        except ValueError:
            errors.append(f"インデックス \"{idx_str}\" が整数ではありません")
            continue

        # 0. 空訳文チェック
        if not msgstr:
            errors.append(f"インデックス \"{idx_str}\": msgstr が空文字列です(未翻訳のまま書き込む操作は無効)")
            continue

        # 0-1. 負数インデックスは誤入力として強制エラー
        if idx < 0:
            errors.append(f"インデックス {idx} は無効です(負数は使用できません。--list でインデックスを確認してください)")
            continue

        # 1. インデックス位置の msgid と照合
        entry: _Entry | None = None
        if 0 <= idx < total and (expected_msgid is None or entries[idx].msgid == expected_msgid):
            entry = entries[idx]
        elif expected_msgid is not None:
            # 2. ズレている → msgid で再解決
            matches = [e for e in entries if e.msgid == expected_msgid]
            if len(matches) == 1:
                entry = matches[0]
                warns.append(
                    f"インデックス {idx} の msgid が現在のリストと一致しません → "
                    f"msgid 照合で [{entry.index}] に再解決して書き込みます"
                    f"(バッチを作る直前に --list を取り直してください)"
                )
            elif len(matches) > 1:
                candidates = ", ".join(f"[{e.index}] {e.location}" for e in matches)
                errors.append(
                    f"インデックス {idx}: msgid \"{expected_msgid[:60]}\" が複数の"
                    f"未翻訳エントリーに一致します(msgctxt 違いの可能性)。\n"
                    f"       一致した候補: {candidates}\n"
                    f"       --list を取り直して正しいインデックスで指定し直してください"
                )
                continue
            else:
                errors.append(
                    f"インデックス {idx}: msgid \"{expected_msgid[:60]}\" は未翻訳"
                    f"エントリーに見つかりません(翻訳済みか、原文が異なります)"
                )
                continue
        else:
            errors.append(f"インデックス {idx} は範囲外です(0–{total - 1})")
            continue

        # 3. プレースホルダー照合(複数形は msgid_plural を基準にする)
        base = entry.msgid_plural or entry.msgid
        expected_ph = _extract_placeholders(base)
        actual_ph = _extract_placeholders(msgstr)
        ph_error = _check_placeholders(expected_ph, actual_ph)
        if ph_error:
            errors.append(
                f"[{entry.index}] プレースホルダーが一致しないため書き込みません\n"
                f"       {ph_error}\n"
                f"       msgid: \"{base[:80]}\""
            )
            continue

        # 4. 同一エントリーへの重複書き込みを検出
        first_lineno = entry.msgstr_linenos[0][0]
        if first_lineno in claimed:
            errors.append(
                f"インデックス {idx}: エントリー [{entry.index}] への書き込みが"
                f"重複しています(キー \"{claimed[first_lineno]}\" と同じ書き込み先)"
            )
            continue
        claimed[first_lineno] = idx_str

        escaped = _escape(msgstr)
        for lineno, plural_n in entry.msgstr_linenos:
            if plural_n is None:
                writes[lineno] = f'msgstr "{escaped}"\n'
            else:
                writes[lineno] = f'msgstr[{plural_n}] "{escaped}"\n'
        written_count += 1

    for msg in warns:
        print(f"[WARN] {msg}", file=sys.stderr)
    for msg in errors:
        print(f"[ERROR] {msg}", file=sys.stderr)

    if not writes:
        print("[ERROR] 書き込める翻訳がありません", file=sys.stderr)
        return 2

    # 行の置換
    new_lines = list(lines)
    for lineno, replacement in writes.items():
        new_lines[lineno - 1] = replacement

    # ファイルへ書き戻し
    try:
        po_path.write_text(''.join(new_lines), encoding='utf-8')
    except OSError as e:
        print(f"[ERROR] 書き込みエラー: {e}", file=sys.stderr)
        return 2

    # 書き込み後の残件数(未翻訳 - 今回書いた分)
    remaining = total - written_count
    pct = int(written_count / total * 100) if total else 0

    validate_script = Path(__file__).resolve().parent / "validate_po.py"

    print(
        f"✅ {written_count}件書き込みました。"
        f"進捗: {written_count}/{total} ({pct}%), 残り {remaining}件"
    )
    if errors:
        print(f"⚠️ {len(errors)}件は書き込めませんでした(上記 [ERROR] を確認)")
    print(f"次: python {validate_script} {po_path} --check-terminal で検証してから次のバッチへ")

    return 2 if errors else 0


# ---------------------------------------------------------------------------
# コマンド: --blank
# ---------------------------------------------------------------------------

_MSGSTR_LINE_RE = re.compile(r'^(msgstr(?:\[\d+\])?)\s+"')


def _blank_msgstrs(lines: list[str]) -> list[str]:
    """
    ヘッダー以外の msgstr を空にした行リストを返す。折り返しの継続行は落とす。
    コメントと obsolete (#~) はそのまま残す。
    """
    result: list[str] = []
    msgid = ""
    state = ""  # "msgid" / "msgstr"(空にした) / ""(その他)

    for raw in lines:
        line = raw.strip().lstrip('\ufeff')

        if line.startswith('#'):
            result.append(raw)
            continue

        if line.startswith('"'):
            if state == "msgstr":
                continue
            if state == "msgid":
                msgid += _unescape(line[1:-1])
            result.append(raw)
            continue

        m = re.match(r'^msgid\s+"(.*)"$', line)
        if m:
            msgid = _unescape(m.group(1))
            state = "msgid"
            result.append(raw)
            continue

        m = _MSGSTR_LINE_RE.match(line)
        if m and msgid:  # msgid が空ならヘッダー
            state = "msgstr"
            result.append(f'{m.group(1)} ""\n')
            continue

        state = ""
        result.append(raw)

    return result


def cmd_blank(po_path: Path) -> int:
    # 書く前の照合には validate_po.py のパーサーを使う(apply 側とは別の実装で
    # 元の全エントリーを数えるため)
    import validate_po

    if not po_path.name.lower().endswith("-fuzzy.po"):
        print(
            f"[ERROR] --blank はファイル名が -fuzzy.po で終わるものだけを受け付けます: {po_path}\n"
            f"  翻訳済みの .po を渡すと、正しい訳まで空になります。GlotPress で状態を\n"
            f"  fuzzy に絞ってエクスポートした -fuzzy.po を渡してください",
            file=sys.stderr,
        )
        return 2

    out_path = po_path.with_name(f"{po_path.stem}-blank{po_path.suffix}")
    try:
        lines = _read_lines(po_path)
    except (OSError, UnicodeDecodeError) as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        return 2

    originals = validate_po.parse_po(''.join(lines).lstrip('\ufeff'))
    if not originals:
        print(f"直すものがありません(翻訳エントリーが 0 件です): {po_path}")
        return 0

    if out_path.exists():
        print(
            f"[ERROR] 出力先が既にあるため上書きしません: {out_path}\n"
            f"  前回の写しなら、Import が済んだのを確かめてから消してください",
            file=sys.stderr,
        )
        return 2

    fuzzy_count = sum(1 for e in originals if e.is_fuzzy)
    if fuzzy_count:
        print(
            f"[ERROR] #, fuzzy の付いたエントリーが {fuzzy_count} 件あるため、写しを作りません。\n"
            f"  翻訳済みが混ざった .po だと、正しい訳まで空になります。GlotPress で状態を\n"
            f"  fuzzy に絞ってエクスポートし直してください。\n"
            f"  エクスポートし直せない場合は .po エディターで直してください",
            file=sys.stderr,
        )
        return 2

    new_lines = _blank_msgstrs(lines)
    expected = [(e.msgid, e.msgid_plural) for e in originals]
    actual = [(e.msgid, e.msgid_plural) for e in _find_untranslated(new_lines)]
    if actual != expected:
        print(
            f"[ERROR] 写しの未翻訳一覧が元のエントリーと一致しないため、書き込みません"
            f"(元: {len(expected)} 件 / 写し: {len(actual)} 件)",
            file=sys.stderr,
        )
        return 2

    try:
        with out_path.open('x', encoding='utf-8') as f:
            f.write(''.join(new_lines))
    except OSError as e:
        print(f"[ERROR] 書き込みエラー: {e}", file=sys.stderr)
        return 2

    print(f"✅ {len(actual)}件の訳を空にした写しを作りました: {out_path}")
    print(f"次: python {Path(__file__).resolve()} {out_path} --list")
    return 0


# ---------------------------------------------------------------------------
# ヘルパー
# ---------------------------------------------------------------------------

_LINE_BREAK_RE = re.compile(r'\r\n|\r|\n')


def _split_lines(text: str) -> list[str]:
    """
    改行(\\r\\n / \\r / \\n)だけで行に分け、各行に改行を残す。

    str.splitlines() は使わない。U+2028 / U+2029 / U+0085 / \\x0b / \\x0c /
    \\x1c〜\\x1e でも行を区切るため、これらを生のまま含む msgid が途中で切れ、
    エントリーごと未翻訳の列挙から落ちる。
    (validate_po.py の split_po_lines と同じ分け方にすること)
    """
    lines: list[str] = []
    pos = 0
    for m in _LINE_BREAK_RE.finditer(text):
        lines.append(text[pos:m.end()])
        pos = m.end()
    if pos < len(text):
        lines.append(text[pos:])
    return lines


def _read_lines(po_path: Path) -> list[str]:
    if not po_path.exists():
        raise OSError(f"ファイルが見つかりません: {po_path}")
    try:
        text = po_path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        text = po_path.read_text(encoding='utf-8-sig')
    # 改行を保持した行リストにする
    lines = _split_lines(text)
    # 末尾に改行がない場合の保険
    if lines and not lines[-1].endswith('\n'):
        lines[-1] += '\n'
    return lines


def _load_translations(arg: str) -> dict[str, tuple[str | None, str]]:
    """
    ファイルパスまたはインライン JSON 文字列を
    {インデックス: (照合用msgid または None, 訳文)} に変換する。

    値は "訳文" の文字列(旧形式、照合なし)、または
    {"msgid": "...", "msgstr": "..."} のオブジェクト(推奨、msgid 照合あり)。
    """
    stripped = arg.strip()
    if stripped.startswith('{'):
        data = json.loads(stripped)
    else:
        path = Path(arg)
        if not path.exists():
            raise OSError(f"ファイルが見つかりません: {path}")
        data = json.loads(path.read_text(encoding='utf-8'))

    if not isinstance(data, dict):
        raise ValueError(
            "JSON はオブジェクト ({\"インデックス\": \"訳文\", ...} または "
            "{\"インデックス\": {\"msgid\": ..., \"msgstr\": ...}, ...}) "
            "でなければなりません"
        )

    result: dict[str, tuple[str | None, str]] = {}
    for k, v in data.items():
        if isinstance(v, dict):
            if "msgstr" not in v:
                raise ValueError(
                    f"インデックス \"{k}\": オブジェクト形式には \"msgstr\" キーが必要です"
                )
            if "msgid" not in v:
                raise ValueError(
                    f"インデックス \"{k}\": オブジェクト形式には \"msgid\" キーが必要です"
                    " (msgid照合なしで使いたい場合は文字列形式を使ってください)"
                )
            if not isinstance(v["msgid"], str):
                raise ValueError(
                    f"インデックス \"{k}\": \"msgid\" の値は文字列でなければなりません"
                    f" (受け取った型: {type(v['msgid']).__name__})"
                )
            if not isinstance(v["msgstr"], str):
                raise ValueError(
                    f"インデックス \"{k}\": \"msgstr\" の値は文字列でなければなりません"
                    f" (受け取った型: {type(v['msgstr']).__name__})"
                )
            result[str(k)] = (v["msgid"], v["msgstr"])
        else:
            if not isinstance(v, str):
                raise ValueError(
                    f"インデックス \"{k}\": 値は文字列またはオブジェクトでなければなりません"
                    f" (受け取った型: {type(v).__name__})"
                )
            result[str(k)] = (None, v)
    return result


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------

def _int_arg(value: str) -> int:
    """整数オプションのパース(エラーメッセージを日本語に保つ)。"""
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"整数を指定してください: {value}")


def main(argv: list[str] | None = None) -> int:
    if sys.platform == 'win32':
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')

    parser = argparse.ArgumentParser(
        description=".po ファイルへの日本語訳バッチ書き込み",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("po_file", metavar="PO_FILE", help=".po ファイルのパス")
    parser.add_argument(
        "translations",
        metavar="TRANSLATIONS",
        nargs="?",
        help="JSON ファイルパスまたはインライン JSON(--list 指定時は不要)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_mode",
        help="未翻訳エントリーを一覧表示する",
    )
    parser.add_argument(
        "--blank",
        action="store_true",
        help="訳を空にした写し ({元の名前}-blank.po) を作る(fuzzy の直し用)",
    )
    # default は None(未指定)。0 を既定値にすると `--start 0` の明示指定と
    # 区別できず、--list なしの `--start 0` を弾けなくなる
    parser.add_argument(
        "--start", type=_int_arg, default=None, metavar="N",
        help="表示開始インデックス(--list 用。デフォルト: 0)",
    )
    parser.add_argument(
        "--count", type=_int_arg, default=None, metavar="N",
        help="表示件数(--list 用。省略時: すべて)",
    )

    args_list = list(argv) if argv is not None else sys.argv[1:]

    # 引数なしは argparse 標準の usage 1行より親切なフルヘルプを出す
    if not args_list:
        parser.print_help()
        return 2

    # -h / --help はここで表示され SystemExit(0) になる(終了コード 0)
    # intermixed は、`ja.po --list t.json` の順でも Python 3.10 で TRANSLATIONS を受け取れる
    args = parser.parse_intermixed_args(args_list)
    po_path = Path(args.po_file)

    if args.blank:
        if (args.list_mode or args.translations is not None
                or args.start is not None or args.count is not None):
            print(
                "[ERROR] --blank は --list / --start / --count / TRANSLATIONS と同時に指定できません",
                file=sys.stderr,
            )
            return 2
        return cmd_blank(po_path)

    if args.list_mode:
        if args.translations is not None:
            print(
                f"[ERROR] --list と TRANSLATIONS は同時に指定できません: {args.translations}",
                file=sys.stderr,
            )
            return 2
        return cmd_list(po_path, args.start if args.start is not None else 0, args.count)

    # --start / --count は --list 専用。TRANSLATIONS の有無より先に弾かないと、
    # `ja.po --start 20` に対して「TRANSLATIONS を指定してください」という
    # 見当違いの案内が出てしまう
    if args.start is not None or args.count is not None:
        print("[ERROR] --start / --count は --list と一緒に指定してください", file=sys.stderr)
        return 2

    if args.translations is None:
        print("[ERROR] TRANSLATIONS を指定してください(未翻訳エントリーの一覧表示は --list)", file=sys.stderr)
        return 2

    return cmd_apply(po_path, args.translations)


if __name__ == '__main__':
    sys.exit(main())
