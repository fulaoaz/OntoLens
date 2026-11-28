"""Fill the verified track-3 DOCX without rebuilding its unaffected package parts.

This local-only builder never uploads and never reads identity records implicitly.
Authoring dependencies: Python standard library. Render and inspect the output
separately; successful generation is not a submission or a final acceptance test.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from xml.dom import minidom
from zipfile import ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / ".runtime/official-word"
TEMPLATE_SHA256 = "cbd2af426687cac5c0c57cc790f36fbaf47f9b9e40d63fdf698d053a43d83d66"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
SLOTS = {"abstract", "technologies", "display", "section1_1", "section1_2",
         "section1_3", "section1_4", "chapter2", "references"}
BLOCKS = {
    "section1_1": ("4C1C8143", "1E624425"),
    "section1_2": ("0C8490A2", "78BC929B"),
    "section1_3": ("680F0FE4", "09791C43"),
    "section1_4": ("24008B34", "649E7619"),
    "chapter2": ("7CBBF845", "69A3AC30"),
    "references": ("6FBA3D1C", "35E467D5", "6A63B597"),
}
PRIVATE_KEYS = {"school", "team", "teacher", "members", "leader_phone", "leader_email",
                "identity_confirmed", "team_contribution", "contribution_confirmed",
                "team_photo_note", "team_photo_note_confirmed"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def children(node, local: str):
    return [x for x in node.childNodes if x.nodeType == x.ELEMENT_NODE and x.localName == local]


def first(node, local: str):
    found = children(node, local)
    return found[0] if found else None


def element(doc, qualified: str, attrs: dict | None = None):
    ns = W if qualified.startswith("w:") else None
    value = doc.createElementNS(ns, qualified)
    for key, item in (attrs or {}).items():
        value.setAttribute(key, str(item))
    return value


def parse_content(path: Path) -> dict[str, list[str]]:
    source = path.read_text(encoding="utf-8-sig")
    output: dict[str, list[str]] = {}
    current = None
    for line in source.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            if current not in SLOTS or current in output:
                raise ValueError(f"Unknown or duplicate content slot: {current}")
            output[current] = []
        elif current is not None:
            output[current].append(line)
    if set(output) != SLOTS:
        raise ValueError(f"Missing content slots: {sorted(SLOTS - set(output))}")
    result = {}
    for slot, lines in output.items():
        paragraphs = [re.sub(r"\s*\n\s*", " ", p).strip()
                      for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
        if not paragraphs:
            raise ValueError(f"Empty content slot: {slot}")
        if any(p.startswith(("#", "```", "|")) for p in paragraphs):
            raise ValueError(f"Use prose paragraphs in slot: {slot}")
        result[slot] = paragraphs
    return result


def count_chars(text: str) -> int:
    # Conservative: every non-whitespace Unicode code point counts, including
    # punctuation and Latin letters; not an unverified claim about portal counting.
    return sum(not char.isspace() for char in text)


def validate_private(data: dict) -> None:
    if not isinstance(data, dict) or set(data) - PRIVATE_KEYS:
        raise ValueError("Private fields must be an object with documented keys only")
    members = data.get("members", [])
    if not isinstance(members, list) or len(members) > 3 or any(not isinstance(x, str) for x in members):
        raise ValueError("members must contain no more than three strings")
    for key in PRIVATE_KEYS - {"members", "identity_confirmed", "contribution_confirmed", "team_photo_note_confirmed"}:
        if key in data and (not isinstance(data[key], str) or len(data[key]) > 1500):
            raise ValueError(f"Invalid private text field: {key}")
    for key in ("identity_confirmed", "contribution_confirmed", "team_photo_note_confirmed"):
        if key in data and type(data[key]) is not bool:
            raise ValueError(f"{key} must be boolean")
    if count_chars(data.get("team_contribution", "")) > 300:
        raise ValueError("Team contribution exceeds the official 300-character limit")
    if data.get("team_contribution") and not data.get("contribution_confirmed"):
        raise ValueError("Human-supplied contribution needs contribution_confirmed=true")


def make_paragraph(doc, exemplar, text: str, identity: str, *, table: bool = False):
    paragraph = exemplar.cloneNode(deep=True)
    for item in list(paragraph.childNodes):
        if item.nodeType != item.ELEMENT_NODE or item.localName != "pPr":
            paragraph.removeChild(item)
    # Word's ST_LongHexNumber requires paraId < 0x80000000.
    para_id = int(digest(identity.encode())[:8], 16) & 0x7FFFFFFF
    paragraph.setAttributeNS(W14, "w14:paraId", f"{para_id:08X}")
    props = first(paragraph, "pPr")
    if props is None:
        props = element(doc, "w:pPr")
        paragraph.appendChild(props)
    for local in ("numPr", "pStyle", "sectPr"):
        for old in children(props, local):
            props.removeChild(old)
    if table:
        for old in children(props, "jc"):
            props.removeChild(old)
        # Paragraph mark properties must follow jc in the OOXML sequence.
        props.insertBefore(element(doc, "w:jc", {"w:val": "left"}), first(props, "rPr"))
    run = element(doc, "w:r")
    rprops = first(props, "rPr")
    rprops = rprops.cloneNode(deep=True) if rprops is not None else element(doc, "w:rPr")
    for local in ("b", "i", "color", "sz", "szCs", "rFonts"):
        for old in children(rprops, local):
            rprops.removeChild(old)
    # These are the template's own body font and size, not a replacement preset.
    rprops.appendChild(element(doc, "w:rFonts", {"w:ascii": "微软雅黑", "w:hAnsi": "微软雅黑", "w:eastAsia": "微软雅黑"}))
    rprops.appendChild(element(doc, "w:color", {"w:val": "000000"}))
    rprops.appendChild(element(doc, "w:sz", {"w:val": "24"}))
    rprops.appendChild(element(doc, "w:szCs", {"w:val": "24"}))
    run.appendChild(rprops)
    value = element(doc, "w:t", {"xml:space": "preserve"})
    value.appendChild(doc.createTextNode(text))
    run.appendChild(value)
    paragraph.appendChild(run)
    return paragraph


def image_dimensions(data: bytes) -> tuple[int, int, str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        width, height = struct.unpack(">II", data[16:24])
        return width, height, "png"
    if data.startswith(b"\xff\xd8"):
        cursor = 2
        while cursor + 4 <= len(data):
            if data[cursor] != 255:
                cursor += 1
                continue
            marker = data[cursor + 1]
            cursor += 2
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                continue
            length = int.from_bytes(data[cursor:cursor + 2], "big")
            if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                height, width = struct.unpack(">HH", data[cursor + 3:cursor + 7])
                return width, height, "jpg"
            if length < 2:
                break
            cursor += length
    raise ValueError("Assets must be valid PNG or JPEG images")


def add_image(doc, parent, exemplar, asset: dict, number: int, parts: dict[str, bytes], rels, types):
    raw = Path(asset["path"]).read_bytes()
    if digest(raw) != asset["sha256"]:
        raise ValueError(f"Asset hash mismatch: {asset['slot']}")
    width, height, extension = image_dimensions(raw)
    if min(width, height) < 1:
        raise ValueError("Invalid image dimensions")
    max_width = 5.5 if asset["slot"] != "team_photo" else 5.1
    max_height = 6.3 if asset["slot"] != "team_photo" else 2.4
    scale = min(max_width * 914400 / width, max_height * 914400 / height)
    cx, cy = round(width * scale), round(height * scale)
    name = f"official-{number:02d}-{digest(raw)[:12]}.{extension}"
    rid = f"rIdOntoLensOfficial{number}"
    if any(x.getAttribute("Id") == rid for x in rels.documentElement.childNodes if x.nodeType == x.ELEMENT_NODE):
        raise ValueError(f"Relationship collision: {rid}")
    relation = rels.createElement("Relationship")
    for key, value in {"Id": rid, "Type": R + "/image", "Target": "media/" + name}.items():
        relation.setAttribute(key, value)
    rels.documentElement.appendChild(relation)
    if not any(x.getAttribute("Extension") == extension for x in types.documentElement.childNodes if x.nodeType == x.ELEMENT_NODE):
        default = types.createElement("Default")
        default.setAttribute("Extension", extension)
        default.setAttribute("ContentType", "image/png" if extension == "png" else "image/jpeg")
        types.documentElement.appendChild(default)
    parts["word/media/" + name] = raw
    paragraph = make_paragraph(doc, exemplar, "", f"asset-{number}")
    run = first(paragraph, "r")
    run.removeChild(first(run, "t"))
    drawing = minidom.parseString(f'''<w:drawing xmlns:w="{W}" xmlns:r="{R}"
      xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
      xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
      xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">
      <wp:inline distT="0" distB="0" distL="0" distR="0"><wp:extent cx="{cx}" cy="{cy}"/>
      <wp:docPr id="{100 + number}" name="Official asset {number}"/><wp:cNvGraphicFramePr>
      <a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr><a:graphic>
      <a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic>
      <pic:nvPicPr><pic:cNvPr id="{100 + number}" name="{name}"/><pic:cNvPicPr/></pic:nvPicPr>
      <pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
      <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
      <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData>
      </a:graphic></wp:inline></w:drawing>''').documentElement
    drawing.getElementsByTagName("wp:docPr")[0].setAttribute("descr", asset["caption"])
    run.appendChild(doc.importNode(drawing, deep=True))
    parent.appendChild(paragraph)
    parent.appendChild(make_paragraph(doc, exemplar, asset["caption"], f"caption-{number}", table=asset["slot"] == "team_photo"))


def build(args) -> dict:
    template = args.template.resolve()
    template_bytes = template.read_bytes()
    if digest(template_bytes) != TEMPLATE_SHA256:
        raise ValueError("The template SHA256 differs from the verified official V1 template")
    content = parse_content(args.content)
    char_counts = {key: count_chars("".join(value)) for key, value in content.items()}
    if char_counts["abstract"] > 500:
        raise ValueError("Abstract exceeds the official 500-character limit")
    private = json.loads(args.private_fields.read_text(encoding="utf-8-sig")) if args.private_fields else {}
    validate_private(private)
    assets = json.loads(args.assets.read_text(encoding="utf-8-sig")) if args.assets else []
    if not isinstance(assets, list):
        raise ValueError("Asset manifest must be a list")
    for asset in assets:
        if not isinstance(asset, dict) or set(asset) != {"slot", "path", "sha256", "caption"}:
            raise ValueError("Each asset needs slot, path, sha256 and caption")
        if asset["slot"] not in SLOTS | {"team_photo"} or asset["slot"] in {"abstract", "technologies"}:
            raise ValueError("Unsupported asset slot")
        if not re.fullmatch(r"[0-9a-f]{64}", asset["sha256"]) or not asset["caption"].strip():
            raise ValueError("Every asset needs a SHA256 and meaningful caption")
    pending = [f"content:{key}" for key, value in content.items()
               if re.search(r"待补|待核对|待冻结|待回填|待验收|待本轮开发验收", "".join(value))]
    for key in ("school", "team", "teacher", "leader_phone", "leader_email"):
        if not private.get(key):
            pending.append(f"identity:{key}")
    if not private.get("members") or not all(private.get("members", [])):
        pending.append("identity:members")
    if not private.get("identity_confirmed"):
        pending.append("identity:official_record_confirmation")
    if not private.get("team_contribution"):
        pending.append("team_contribution:human_confirmed_text")
    has_photo = any(a["slot"] == "team_photo" for a in assets)
    if not has_photo and not (private.get("team_photo_note") and private.get("team_photo_note_confirmed")):
        pending.append("team_photo:photo_or_confirmed_absence_note")
    if not any(a["slot"] == "display" for a in assets):
        pending.append("display:current_run_screenshots")
    if not any(a["slot"] == "section1_3" for a in assets):
        pending.append("agent:verified_call_relationship_diagram")
    if args.require_ready and pending:
        raise ValueError("Not ready for a submission candidate: " + ", ".join(pending))
    build_id = args.build_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", build_id):
        raise ValueError("Use a safe, unique build identifier")
    output_dir = OUTPUT_ROOT / build_id
    if output_dir.exists():
        raise FileExistsError(f"Build directory already exists: {output_dir}")
    with ZipFile(template) as archive:
        entries = archive.infolist()
        original = {item.filename: archive.read(item.filename) for item in entries}
    parts = dict(original)
    doc = minidom.parseString(parts["word/document.xml"])
    body = doc.getElementsByTagNameNS(W, "body")[0]
    paragraph_map = {p.getAttributeNS(W14, "paraId"): p for p in children(body, "p")}
    exemplar = paragraph_map["24008B34"].cloneNode(deep=True)
    table = first(body, "tbl")
    rows = children(table, "tr")
    if len(rows) != 14:
        raise ValueError("Official template table structure changed")
    table_exemplar = first(children(rows[10], "tc")[1], "p").cloneNode(deep=True)
    slot_parents = {}

    def fill_cell(row: int, col: int, values: list[str], slot: str):
        cell = children(rows[row - 1], "tc")[col - 1]
        for old in list(cell.childNodes):
            if old.nodeType == old.ELEMENT_NODE and old.localName != "tcPr":
                cell.removeChild(old)
        for index, text in enumerate(values):
            cell.appendChild(make_paragraph(doc, table_exemplar, text, f"{slot}-{index}", table=True))
        slot_parents[slot] = cell

    for key, row in (("school", 2), ("team", 3), ("leader_phone", 6), ("leader_email", 7)):
        fill_cell(row, 2, [private.get(key) or "待核对：与官网报名记录一致后填写"], key)
    fill_cell(5, 2, [private.get("teacher") or "待核对"], "teacher")
    members = private.get("members", [])
    for index in range(3):
        value = (members[index] or "待核对") if index < len(members) else ("" if members else "待核对")
        fill_cell(5, index + 3, [value], f"member-{index}")
    fill_cell(8, 2, [private.get("team_photo_note") or ("" if has_photo else "待补：经本人确认可使用的团队合照；如确实无法提供，按官方指引说明原因。")], "team_photo")
    fill_cell(9, 2, [private.get("team_contribution") or "待核对：保留官方栏目，实际贡献说明由用户提供或确认，限300字以内。"], "team_contribution")
    fill_cell(12, 2, content["abstract"], "abstract")
    fill_cell(13, 2, content["technologies"], "technologies")
    fill_cell(14, 2, content["display"], "display")
    for slot, ids in BLOCKS.items():
        anchor = paragraph_map[ids[0]]
        generated = []
        for index, text in enumerate(content[slot]):
            # URL-heavy references reuse the template's left-aligned content
            # pattern to avoid stretching a short Chinese line before a URL.
            paragraph = make_paragraph(doc, exemplar, text, f"{slot}-{index}", table=slot == "references")
            body.insertBefore(paragraph, anchor)
            generated.append(paragraph)
        for para_id in ids:
            body.removeChild(paragraph_map[para_id])
        slot_parents[slot] = generated[-1]
    rels = minidom.parseString(parts["word/_rels/document.xml.rels"])
    types = minidom.parseString(parts["[Content_Types].xml"])
    for number, asset in enumerate(assets, 1):
        parent = slot_parents[asset["slot"]]
        if parent.localName == "p":
            # Insert body images directly after their prose block, before the
            # next official heading. A temporary container avoids any paragraph
            # nesting, which WordprocessingML does not permit.
            fragment = doc.createElement("temporary")
            add_image(doc, fragment, exemplar, asset, number, parts, rels, types)
            next_node = parent.nextSibling
            for node in list(fragment.childNodes):
                body.insertBefore(node, next_node)
                slot_parents[asset["slot"]] = node
        else:
            add_image(doc, parent, table_exemplar, asset, number, parts, rels, types)
    parts["word/document.xml"] = doc.toxml(encoding="utf-8")
    allowed_changes = {"word/document.xml"}
    if assets:
        parts["word/_rels/document.xml.rels"] = rels.toxml(encoding="utf-8")
        parts["[Content_Types].xml"] = types.toxml(encoding="utf-8")
        allowed_changes |= {"word/_rels/document.xml.rels", "[Content_Types].xml"}
    changed = [name for name in original if original[name] != parts[name]]
    if set(changed) - allowed_changes:
        raise ValueError("An unexpected template package part changed")
    original_doc = minidom.parseString(original["word/document.xml"])
    geometry_before = [node.toxml() for node in original_doc.getElementsByTagNameNS(W, "sectPr")]
    geometry_after = [node.toxml() for node in doc.getElementsByTagNameNS(W, "sectPr")]
    if geometry_before != geometry_after:
        raise ValueError("Template section geometry changed")
    output_dir.mkdir(parents=True)
    output_path = output_dir / "OntoLens-赛题3-官方套版-准备稿.docx"
    with ZipFile(output_path, "w") as archive:
        for item in entries:
            archive.writestr(copy.copy(item), parts.pop(item.filename))
        for name, raw in sorted(parts.items()):
            item = ZipInfo(name, date_time=(2026, 11, 26, 0, 0, 0))
            item.compress_type = 8
            archive.writestr(item, raw)
    if digest(template.read_bytes()) != TEMPLATE_SHA256:
        raise ValueError("The retained template changed during authoring")
    report = {
        "status": "prepared", "required_fields_complete": not pending,
        # A document builder cannot prove final code/package acceptance, user
        # approval or the upload gate, even when every form field is populated.
        "ready_for_submission": False,
        "build_id": build_id, "docx": str(output_path), "docx_sha256": digest(output_path.read_bytes()),
        "template_sha256": TEMPLATE_SHA256, "content_sha256": digest(args.content.read_bytes()),
        "template_unchanged": True, "section_geometry_unchanged": True,
        "changed_package_parts": changed, "preserve_only_parts_unchanged": True,
        "character_count_method": "all_non_whitespace_unicode_codepoints_including_punctuation_and_latin",
        "character_counts": char_counts,
        "official_limited_fields": {"abstract": {"count": char_counts["abstract"], "limit": 500},
                                    "team_contribution": {"count": count_chars(private.get("team_contribution", "")), "limit": 300}},
        "private_fields_supplied": bool(args.private_fields), "pending_fields": pending,
        "asset_count": len(assets), "render_status": "not_run_by_builder",
        "uploads_performed": False, "professional_review_asserted": False,
        "final_acceptance_asserted": False,
        "preserve_only_inventory": [{"name": item.filename, "size": item.file_size,
                                     "sha256": digest(original[item.filename])}
                                    for item in entries if item.filename not in allowed_changes],
    }
    (output_dir / "build-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, required=True, help="Retained official V1 DOCX; verified SHA256 required")
    parser.add_argument("--content", type=Path, default=ROOT / "submission/official-material-content.md")
    parser.add_argument("--private-fields", type=Path, help="Explicit private identity/confirmed contribution JSON; never auto-discovered")
    parser.add_argument("--assets", type=Path, help="Private image list: slot, path, sha256, caption; no implicit screenshots")
    parser.add_argument("--build-id", help="New build directory name; refuses to overwrite")
    parser.add_argument("--require-ready", action="store_true", help="Reject unresolved source and form fields before creating files")
    args = parser.parse_args()
    try:
        report = build(args)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(2, f"official-word: {error}\n")
    print(json.dumps({key: report[key] for key in ("status", "ready_for_submission", "docx", "docx_sha256", "pending_fields")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
