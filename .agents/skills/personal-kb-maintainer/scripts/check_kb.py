#!/usr/bin/env python3
"""Automated integrity checker for Moyi's Personal AI Knowledge Base (Obsidian + GitHub)."""

import json
import os
import re
import sys
import urllib.parse

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


def parse_simple_yaml(yaml_text: str) -> dict:
    """Fallback minimal YAML parser when PyYAML is not installed."""
    data = {}
    current_key = None
    for raw_line in yaml_text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if re.match(r"^\s*-\s+", raw_line) and current_key:
            item = re.sub(r"^\s*-\s+", "", raw_line).strip().strip("'\"")
            if not isinstance(data.get(current_key), list):
                data[current_key] = []
            data[current_key].append(item)
            continue
        m = re.match(r"^([A-Za-z0-9_]+)\s*:\s*(.*)$", raw_line)
        if m:
            k, v = m.group(1), m.group(2).strip()
            current_key = k
            if v in ("", ">-", "|"):
                data[k] = ""
            elif v.startswith("[") and v.endswith("]"):
                data[k] = [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
            else:
                data[k] = v.strip("'\"")
    return data


def check_vault(root: str) -> int:
    root = os.path.abspath(root)
    all_mds = []
    kb_mds = []
    skill_mds = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".obsidian", ".git")]
        for fn in sorted(filenames):
            if fn.endswith(".md"):
                p = os.path.join(dirpath, fn)
                all_mds.append(p)
                rel_norm = os.path.relpath(p, root).replace("\\", "/")
                if rel_norm.startswith(".agents/"):
                    skill_mds.append(p)
                else:
                    kb_mds.append(p)

    yaml_errors = []
    bom_files = []
    crlf_files = []
    broken_links = []
    out_of_repo_links = []
    unbalanced_fences = []

    kb_required = {"title", "category", "layer", "updated", "summary", "tags"}

    for p in all_mds:
        rel = os.path.relpath(p, root)
        with open(p, "rb") as bf:
            raw_bytes = bf.read()
        if raw_bytes.startswith(b"\xef\xbb\xbf"):
            bom_files.append(rel)
        if b"\r\n" in raw_bytes:
            crlf_files.append(rel)

        text = raw_bytes.decode("utf-8")
        lines = text.splitlines()

        # 1. YAML frontmatter
        if not lines or lines[0].strip() != "---":
            yaml_errors.append(f"{rel}: missing opening ---")
        else:
            try:
                end_idx = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
                yaml_block = "\n".join(lines[1:end_idx])
                parsed = yaml.safe_load(yaml_block) if yaml else parse_simple_yaml(yaml_block)
                if not isinstance(parsed, dict):
                    yaml_errors.append(f"{rel}: frontmatter is not a YAML mapping")
                elif p in kb_mds:
                    missing = sorted(kb_required - set(parsed.keys()))
                    if missing:
                        yaml_errors.append(f"{rel}: missing required YAML keys {missing}")
                else:
                    if not parsed.get("name") or not parsed.get("description"):
                        yaml_errors.append(f"{rel}: skill missing name/description")
            except StopIteration:
                yaml_errors.append(f"{rel}: missing closing ---")
            except Exception as exc:
                yaml_errors.append(f"{rel}: YAML parse error: {exc}")

        # 2. Fenced code block balance & link scan
        fence_char = None
        fence_len = 0
        for idx, ln in enumerate(lines):
            m = re.match(r"^\s*(`{3,}|~{3,})(.*)$", ln)
            if m:
                ticks, rest = m.group(1), m.group(2)
                ch = ticks[0]
                if fence_char is None:
                    fence_char = ch
                    fence_len = len(ticks)
                elif ch == fence_char and len(ticks) >= fence_len and rest.strip() == "":
                    fence_char = None
                    fence_len = 0
                continue
            if fence_char is not None:
                continue

            ln_clean = re.sub(r"`[^`]*`", "", ln)
            for lm in re.finditer(r"!?\[[^\]]*\]\((<[^>]+>|[^)\s]+)\)", ln_clean):
                target = lm.group(1).strip("<>")
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                target_no_anchor = target.split("#")[0]
                if not target_no_anchor:
                    continue
                decoded = urllib.parse.unquote(target_no_anchor)
                full_target = os.path.abspath(os.path.join(os.path.dirname(p), decoded))
                if not (full_target.lower().startswith(root.lower() + os.sep) or full_target.lower() == root.lower()):
                    out_of_repo_links.append(f"{rel}:L{idx + 1} -> {target}")
                elif not os.path.exists(full_target):
                    broken_links.append(f"{rel}:L{idx + 1} -> {target}")

        if fence_char is not None:
            unbalanced_fences.append(rel)

    # 3. Bookmarks check
    bm_missing = []
    bm_path = os.path.join(root, ".obsidian", "bookmarks.json")
    if os.path.exists(bm_path):
        with open(bm_path, "r", encoding="utf-8") as f:
            bm = json.load(f)

        def walk_bm(items):
            for it in items:
                if it.get("type") == "file":
                    fp = os.path.join(root, it["path"].replace("/", os.sep))
                    if not os.path.exists(fp):
                        bm_missing.append(it["path"])
                elif it.get("type") == "group":
                    walk_bm(it.get("items", []))

        walk_bm(bm.get("items", []))

    print(f"Vault root: {root}")
    print(f"Markdown files: total={len(all_mds)} (KB={len(kb_mds)}, Skill={len(skill_mds)})")
    print(f"YAML errors: {len(yaml_errors)}")
    print(f"UTF-8 BOM files: {len(bom_files)}")
    print(f"CRLF files: {len(crlf_files)}")
    print(f"Unbalanced code fences: {len(unbalanced_fences)}")
    print(f"Broken internal links: {len(broken_links)}")
    print(f"Out-of-repo relative links: {len(out_of_repo_links)}")
    print(f"Broken Obsidian bookmarks: {len(bm_missing)}")

    for label, items in [
        ("YAML", yaml_errors),
        ("BOM", bom_files),
        ("CRLF", crlf_files),
        ("Fences", unbalanced_fences),
        ("BrokenLinks", broken_links),
        ("OutOfRepoLinks", out_of_repo_links),
        ("Bookmarks", bm_missing),
    ]:
        for item in items:
            print(f"  [{label}] {item}")

    has_error = any([yaml_errors, bom_files, crlf_files, unbalanced_fences, broken_links, out_of_repo_links, bm_missing])
    if has_error:
        print("FAILED: please fix the issues above.")
        return 1
    print("PASS: all knowledge base checks succeeded.")
    return 0


if __name__ == "__main__":
    default_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
    target_root = sys.argv[1] if len(sys.argv) > 1 else default_root
    sys.exit(check_vault(target_root))
