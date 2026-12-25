"""Project published chat content into bounded model input without altering the archive."""

import json

from assistant.context.messages import dump

READERS = {
    "docx": ("word", "word_read"),
    "pptx": ("powerpoint", "ppt_read"),
    "xlsx": ("excel", "excel_read"),
}


def file_ref(file, origin):
    ref = {
        "type": "image_ref" if file["kind"] == "image" else file["kind"],
        "origin": origin,
        "name": file["name"],
        "version": file["version"],
        "arguments": {"file_id": file["id"]},
    }
    if file["kind"] == "image":
        ref["tool_name"] = "attachment_view"
    else:
        ref["skill"], ref["tool_name"] = READERS[file["kind"]]
    return ref


def digest_ref(row, message_id):
    entries = json.loads(row["presentation"]).get("entries")
    ref = {
        "type": "daily_digest",
        "date": row["day"],
        "tool_name": "digest_read",
        "arguments": {"message_id": message_id},
    }
    if entries:
        ref.update(count=len(entries), titles=[entry["title"][:80] for entry in entries[:10]])
    else:
        ref["excerpt"] = row["reply"][:160]
    return ref


def present(group, row, outputs, day):
    """Decorate only replay copies. Tool messages stay paired, unmodified and in place."""
    first, last = group[0], group[-1]
    if row["request"]:
        first.additional_kwargs["original_request"] = row["request"]
    if row["source"].startswith("digest:"):
        ref = digest_ref(row, first.additional_kwargs["message_id"])
        first.additional_kwargs["cards"] = [ref]
        first.content = dump(ref)
    elif not row["request"]:
        kind = "开场问候" if row["source"].startswith("greeting:") else "主动消息"
        first.content = f"【{row['day']} {kind}】" + first.text
        if choices := json.loads(row["presentation"]).get("choices"):
            ref = {"type": "name_choices", "options": choices, "custom": True}
            first.additional_kwargs["cards"] = [ref]
            first.content += "\n" + dump(ref)
    elif row["day"] != day:
        first.content = f"（发于{row['day']}）" + first.text
    if uploads := json.loads(row["attachments"]):
        refs = [file_ref(f, "user") for f in uploads]
        first.additional_kwargs["cards"] = refs
        first.content = dump(refs) + "\n" + first.text
    if outputs:
        refs = [file_ref(f, "assistant") for f in outputs]
        last.additional_kwargs.setdefault("cards", []).extend(refs)
        last.content += "\n" + dump(refs)
