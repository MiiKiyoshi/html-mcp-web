"""Records what the editors write for each review edit into tests/review_edits.json, which
tests/test_received_review.py splices. Run it again when a pinned editor changes:

    python -m tests.record_review <folder with the npm packages of editors/package.json>

Each edit runs in the editors' own library on a fresh load of its file, as the headless hosts load
one for a batch: the file saved before the edit (n0) and after (n1). A file is one of
tests/received.py's or what splicing an earlier edit made of it ("after:<edit>"). Kept are the parts
an edit changed: "before" has them whole as n0 has them, by file and part (null: n0 has it not),
and "edits" as n1 has them, by edit and part: the text put between a common start and end, the whole
text of a new part, null for one taken away."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

RECORD = Path(__file__).with_name("review_edits.json")

#: Every edit by name: its file and its calls, each [call, arguments...] (see DRIVER).
WORD_FIRST, WORD_LAST = "검토가 없는", "마지막 문단"
EDITS: dict[str, tuple[str, list[list]]] = {
    "propose_replace": ("review_docx", [["proposeReplacement", WORD_FIRST, "바꾼 말"]]),
    "propose_insert": ("review_docx", [["proposeInsertion", WORD_FIRST, " 덧붙임"]]),
    "propose_delete": ("review_docx", [["proposeDeletion", WORD_FIRST]]),
    "propose_two": ("review_docx", [["proposeReplacement", WORD_FIRST, "바꾼 말"], ["proposeDeletion", "마지막"]]),
    **{f"{verb}_{name}": ("review_docx", [[f"{verb}Revision", index]])
       for index, name in enumerate(("deletion", "insertion", "lee", "deleted_paragraph", "inserted_paragraph", "format",
                                     "move_from", "move_to", "row")) for verb in ("accept", "reject")},
    **{f"{verb}_replacement": ("review_docx", [["resolveRevisionBatch", [0, 1], verb]]) for verb in ("accept", "reject")},
    "accept_all": ("review_docx", [["acceptAllRevisions"]]),
    "reject_all": ("review_docx", [["rejectAllRevisions"]]),
    "comment": ("review_docx", [["insertComment", WORD_LAST, "이 말을 확인해 주세요"]]),
    "reply": ("review_docx", [["replyToComment", 0, "숫자로 썼습니다"]]),
    "resolve": ("review_docx", [["setCommentResolved", 0, True]]),
    "reopen": ("review_docx", [["setCommentResolved", 1, False]]),
    "edit_comment": ("review_docx", [["setCommentText", 0, "지표를 표로 써 주세요", "최검토"]]),
    "delete_comment": ("review_docx", [["deleteComment", 0]]),
    "delete_commented_words": ("review_docx", [["replaceSpan", "성과 지표", ""]]),
    "type_beside_marks": ("review_docx", [["replaceSpan", "넓히는", "키우는"], ["replaceSpan", "산학", "산업"],
                                          ["replaceSpan", "지표", "수치"], ["replaceSpan", "쪽은", "면은"]]),
    "first_comment": ("word_sample", [["insertComment", "Quarterly", "Which quarter?"]]),
    "reject_own": ("after:propose_replace", [["resolveRevisionBatch", [0, 1], "reject"]]),
    "delete_last_comment": ("after:first_comment", [["deleteComment", 0]]),
    "comment_again": ("after:delete_last_comment", [["insertComment", "Closing", "And this?"]]),
    "reply_old": ("old_comments_docx", [["replyToComment", 0, "숫자로 썼습니다"]]),
    "resolve_old": ("old_comments_docx", [["setCommentResolved", 0, True]]),
    "add_memo": ("hangul_sample", [["insertMemo", 2, 7, 9, "금액을 확인"]]),
    "answer_memo": ("after:add_memo", [["insertMemoReply", 0, "확인했습니다"]]),
    "change_memo": ("after:answer_memo", [["setMemoText", 0, "금액을 다시 확인"]]),
    "remove_answer": ("after:answer_memo", [["removeMemo", 1]]),
    "remove_memo": ("after:answer_memo", [["removeMemo", 0]]),
    "delete_memo_words": ("after:answer_memo", [["deleteText", 2, 5, 6]]),
    "type_beside_memo": ("after:answer_memo", [["insertText", 2, 0, "앞에 "]]),
    "memo_after_removed": ("after:remove_memo", [["insertMemo", 1, 0, 2, "새 메모"], ["insertMemo", 8, 0, 3, "다른 메모"]]),
    "accept_field": ("field_change_docx", [["acceptRevision", 0]]),
    "reject_field": ("field_change_docx", [["rejectRevision", 0]]),
}

DRIVER = r"""
import fs from 'node:fs';
import path from 'node:path';
const { packages, file, format, calls, out } = JSON.parse(fs.readFileSync(0, 'utf8'));
const at = (...parts) => path.join(packages, 'node_modules', ...parts);
const bytes = () => new Uint8Array(fs.readFileSync(file));
const date = '2026-12-24T09:00:00Z', author = 'Agent';
if (format === 'docx') {
  const { createServerAutomationHost } = await import(at('@docx-editor.dev/core/dist/automation.js'));
  const { host } = createServerAutomationHost(bytes());
  const ask = (operation) => {
    const answer = host.execute({ operations: [operation] });
    const result = answer.results?.at(-1);
    if (result?.status !== 'ok') throw new Error(operation.op + ': ' + JSON.stringify(result?.error ?? answer.error));
    return result.value;
  };
  const save = (name) => fs.writeFileSync(path.join(out, name), host.save().bytes);
  const body = ask({ op: 'getBody', document: ask({ op: 'getDocument' }).handle }).handle;
  const span = (words) => {
    for (const paragraph of ask({ op: 'getParagraphs', body }).handles) {
      const start = ask({ op: 'getText', target: paragraph, projection: 'model' }).text.indexOf(words);
      if (start >= 0) return { start: { paragraph, offset: start }, end: { paragraph, offset: start + words.length } };
    }
    throw new Error('no text ' + words);
  };
  const revision = (index) => ask({ op: 'getRevisions', body }).handles[index];
  const comment = (index) => ask({ op: 'getComments', scope: { body } }).handles[index];
  const make = {
    proposeReplacement: (words, text) => ({ span: span(words), text, author }),
    proposeInsertion: (words, text) => ({ span: span(words), text, where: 'After', author }),
    proposeDeletion: (words) => ({ span: span(words), author }),
    acceptRevision: (index) => ({ revision: revision(index) }),
    rejectRevision: (index) => ({ revision: revision(index) }),
    resolveRevisionBatch: (indexes, action) => ({ body, revisions: indexes.map(revision), action }),
    acceptAllRevisions: () => ({ body }),
    rejectAllRevisions: () => ({ body }),
    insertComment: (words, text) => ({ span: span(words), text, author, date }),
    replyToComment: (index, text) => ({ comment: comment(index), text, author, date }),
    setCommentResolved: (index, resolved) => ({ comment: comment(index), resolved }),
    setCommentText: (index, text, author) => ({ comment: comment(index), text, author }),
    deleteComment: (index) => ({ comment: comment(index) }),
    replaceSpan: (words, text) => ({ span: span(words), text }),
  };
  save('n0');
  for (const [op, ...given] of calls) ask({ op, ...make[op](...given) });
  save('n1');
} else {
  globalThis.measureTextWidth = (font, text) => [...text].length * 10;
  const rhwp = await import(at('@rhwp/core/rhwp.js'));
  await rhwp.default({ module_or_path: fs.readFileSync(at('@rhwp/core/rhwp_bg.wasm')) });
  const document = new rhwp.HwpDocument(bytes());
  const save = (name) => fs.writeFileSync(path.join(out, name), document.exportHwpx());
  const memo = (index) => JSON.parse(document.getMemoList())[index].id;
  const make = {
    insertMemo: (paragraph, start, end, text) => [0, paragraph, start, end, JSON.stringify({ author, text })],
    insertMemoReply: (index, text) => [memo(index), JSON.stringify({ author, text })],
    setMemoText: (index, text) => [memo(index), text],
    removeMemo: (index) => [memo(index)],
    deleteText: (paragraph, start, count) => [0, paragraph, start, count],
    insertText: (paragraph, start, text) => [0, paragraph, start, text],
  };
  save('n0');
  for (const [call, ...given] of calls) document[call](...make[call](...given));
  save('n1');
}
"""


def parts_of(data: bytes) -> dict[str, bytes]:
    from tests.received import entries

    return {name: payload for name, (_, payload) in entries(data).items()}


def between(before: str, after: str) -> list:
    """[start, end, text]: *after* is *before* with [start:end] replaced by the text."""
    start = next((index for index, (a, b) in enumerate(zip(before, after)) if a != b), min(len(before), len(after)))
    most = min(len(before), len(after)) - start
    end = next((index for index in range(most) if before[-1 - index] != after[-1 - index]), most)
    return [start, len(before) - end, after[start:len(after) - end]]


def play(name: str, record: dict, o: bytes) -> tuple[bytes, bytes]:
    """The recorded n0 and n1 of the edit *name* of *o*, whose other parts are *o*'s in both."""
    from tests.test_received_save import zipped

    n0 = parts_of(o)
    for part, text in record["before"][EDITS[name][0]].items():
        if text is None:
            n0.pop(part, None)
        else:
            n0[part] = text.encode()
    n1 = dict(n0)
    for part, change in record["edits"][name].items():
        if change is None:
            del n1[part]
        elif isinstance(change, str):
            n1[part] = change.encode()
        else:
            start, end, text = change
            before = n0[part].decode()
            n1[part] = (before[:start] + text + before[end:]).encode()
    return zipped(n0), zipped(n1)


def file_of(start: str, record: dict) -> bytes:
    """The file an edit starts from: a function of tests/received.py, or an earlier edit's splice."""
    from html_mcp_web.received.save import splice_package
    from tests import received

    if not start.startswith("after:"):
        return getattr(received, start)()
    name = start.removeprefix("after:")
    o = file_of(EDITS[name][0], record)
    return splice_package(o, *play(name, record, o), mode="editor").data


def record_edit(packages: Path, name: str, record: dict) -> None:
    start, calls = EDITS[name]
    o = file_of(start, record)
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder)
        (out / "driver.mjs").write_text(DRIVER, "utf-8")
        (out / "o").write_bytes(o)
        job = {"packages": str(packages.resolve()), "file": str(out / "o"), "calls": calls, "out": folder,
               "format": "docx" if "word/document.xml" in parts_of(o) else "hwpx"}
        subprocess.run(["node", str(out / "driver.mjs")], input=json.dumps(job), text=True, check=True)
        n0, n1 = (parts_of((out / which).read_bytes()) for which in ("n0", "n1"))
    before, edit = record["before"].setdefault(start, {}), record["edits"].setdefault(name, {})
    for part in {**n0, **n1}:
        if n0.get(part) == n1.get(part):
            continue
        text = n0[part].decode("utf-8") if part in n0 else None
        if before.setdefault(part, text) != text:
            raise ValueError(f"{name}: the editor wrote {part} of {start} another way than for an earlier edit")
        after = n1[part].decode("utf-8") if part in n1 else None
        edit[part] = between(text, after) if text is not None and after is not None else after


def main() -> None:
    record = {"before": {}, "edits": {}}
    for name in EDITS:
        record_edit(Path(sys.argv[1]), name, record)
        print(name, sorted(record["edits"][name]))
    RECORD.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", "utf-8")


if __name__ == "__main__":
    main()
