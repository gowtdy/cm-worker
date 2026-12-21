# -*- coding: utf-8 -*-
"""Intent extraction helpers for htmlvideo worker."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from html_utility.claude_cli import run_claude_result

INTENT_REQUIRED_FIELDS = ("message", "angle", "audience", "name", "summary")
INTENT_FILENAME = "intent.json"
MAX_UPLOAD_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_UPLOAD_TEXT_LENGTH = 10000
_TEXT_UPLOAD_EXTENSIONS = frozenset({
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json",
    ".srt", ".vtt", ".html", ".htm", ".xml", ".yaml", ".yml", ".rst", ".log",
})


def _extract_docx_bytes(raw_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for para in root.iter():
        if para.tag.endswith("}p") or para.tag == "p":
            texts = [
                node.text
                for node in para.iter()
                if (node.tag.endswith("}t") or node.tag == "t") and node.text
            ]
            if texts:
                paragraphs.append("".join(texts))
    return "\n".join(paragraphs)


def _extract_pdf_bytes(raw_bytes: bytes) -> str:
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            reader = mod.PdfReader(io.BytesIO(raw_bytes))
            return "\n".join((page.extract_text() or "") for page in reader.pages)
        except ImportError:
            continue
    try:
        import fitz  # type: ignore
        with fitz.open(stream=raw_bytes, filetype="pdf") as doc:
            return "\n".join(page.get_text() for page in doc)
    except ImportError:
        pass
    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=True) as tmp_pdf:
            tmp_pdf.write(raw_bytes)
            tmp_pdf.flush()
            proc = subprocess.run(
                [pdftotext_bin, tmp_pdf.name, "-"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode == 0:
                return proc.stdout
    raise ValueError("PDF text extraction runtime is unavailable; please upload .txt/.md/.docx or paste article text")


def _decode_text_bytes(raw_bytes: bytes) -> str:
    if b"\x00" in raw_bytes[:4096]:
        raise ValueError("uploaded file appears to be binary, not plain text")
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _read_upload_raw_bytes(uri: str, logger: logging.Logger) -> tuple[bytes, str]:
    uri_clean = (uri or "").strip()
    parts = uri_clean.split("/")
    if not uri_clean.startswith("/uploads/") or ".." in parts or "\x00" in uri_clean:
        raise ValueError(f"invalid upload uri: {uri!r}")

    rel_subpath = uri_clean[len("/uploads/"):].lstrip("/")
    if not rel_subpath:
        raise ValueError(f"invalid upload uri: {uri!r}")

    uploads_root = os.path.realpath(
        os.environ.get("HTMLVIDEO_UPLOADS_DIR") or "/app/data/uploads"
    )
    candidate_roots = [uploads_root]
    alt_local_root = os.path.realpath("./data/uploads")
    if alt_local_root not in candidate_roots:
        candidate_roots.append(alt_local_root)

    ext = os.path.splitext(rel_subpath)[1].lower()
    for root in candidate_roots:
        full_path = os.path.realpath(os.path.join(root, rel_subpath))
        if full_path != root and full_path.startswith(root + os.sep) and os.path.isfile(full_path):
            size = os.path.getsize(full_path)
            if size > MAX_UPLOAD_FILE_BYTES:
                raise ValueError(f"uploaded file exceeds {MAX_UPLOAD_FILE_BYTES} bytes: {uri}")
            with open(full_path, "rb") as f:
                return f.read(), ext

    nginx_host = (os.environ.get("LOCAL_NGINX_HOST") or "").strip()
    nginx_port = (os.environ.get("LOCAL_NGINX_PORT") or "").strip()
    if nginx_host:
        if nginx_host.startswith(("http://", "https://")):
            base = nginx_host.rstrip("/")
        else:
            host_clean = nginx_host.rstrip("/")
            if nginx_port and ":" not in host_clean:
                base = f"http://{host_clean}:{nginx_port}"
            else:
                base = f"http://{host_clean}"
        url = f"{base}{uri_clean}"
        timeout_raw = (os.environ.get("HTMLVIDEO_UPLOAD_FETCH_TIMEOUT") or "15").strip()
        try:
            fetch_timeout = max(1.0, float(timeout_raw))
        except ValueError:
            fetch_timeout = 15.0
        logger.info(
            f"upload file not on local disk, fetching from local nginx: {url} (timeout={fetch_timeout:.1f}s)"
        )
        with urllib.request.urlopen(url, timeout=fetch_timeout) as resp:
            data = resp.read(MAX_UPLOAD_FILE_BYTES + 1)
            if len(data) > MAX_UPLOAD_FILE_BYTES:
                raise ValueError(f"uploaded file exceeds {MAX_UPLOAD_FILE_BYTES} bytes: {uri}")
            return data, ext

    raise FileNotFoundError(f"uploaded file not found for uri: {uri}")


def check_upload_source_config(logger: logging.Logger) -> None:
    """Startup self-check for source='upload' reachability (local mount or HTTP fallback)."""
    uploads_dir = os.path.realpath(
        os.environ.get("HTMLVIDEO_UPLOADS_DIR") or "/app/data/uploads"
    )
    has_local_dir = os.path.isdir(uploads_dir)
    nginx_host = (os.environ.get("LOCAL_NGINX_HOST") or "").strip()
    nginx_port = (os.environ.get("LOCAL_NGINX_PORT") or "").strip()
    nginx_endpoint = (
        f"{nginx_host}:{nginx_port}"
        if nginx_host and nginx_port and "://" not in nginx_host and ":" not in nginx_host
        else nginx_host
    )
    if has_local_dir and nginx_endpoint:
        logger.info(
            f"upload_source_config local_dir={uploads_dir} (exists) fallback_nginx={nginx_endpoint}"
        )
    elif has_local_dir:
        logger.info(
            f"upload_source_config local_dir={uploads_dir} (exists) fallback_nginx=<unset>"
        )
    elif nginx_endpoint:
        logger.info(
            f"upload_source_config local_dir={uploads_dir} (absent, remote mode) fallback_nginx={nginx_endpoint}"
        )
    else:
        logger.warning(
            f"upload_source_config local_dir={uploads_dir} absent and LOCAL_NGINX_HOST unset; "
            f"source='upload' tasks without inline content will fail"
        )


def load_upload_content(
    uri: str,
    logger: logging.Logger,
    max_length: int = MAX_UPLOAD_TEXT_LENGTH,
) -> str:
    """读取并解析 /uploads/... 文档为纯文本，超出 max_length 时截断。"""
    raw_bytes, ext = _read_upload_raw_bytes(uri, logger)
    if not raw_bytes:
        raise ValueError(f"uploaded file is empty: {uri}")

    if ext == ".docx":
        text = _extract_docx_bytes(raw_bytes)
    elif ext == ".pdf":
        text = _extract_pdf_bytes(raw_bytes)
    elif ext in _TEXT_UPLOAD_EXTENSIONS or ext == "":
        text = _decode_text_bytes(raw_bytes)
    else:
        raise ValueError(f"unsupported upload file extension: {ext!r}")

    text = text.strip()
    if not text:
        raise ValueError(f"extracted text from uploaded file is empty: {uri}")

    if max_length > 0 and len(text) > max_length:
        logger.warning(
            f"upload content truncated from {len(text)} to {max_length} chars for uri:{uri}"
        )
        text = text[:max_length]
    return text


def _build_identify_intent_prompt(content: str) -> str:
    # Self-contained prompt (no leading `/aiflow-identify-intent` slash command):
    # avoids loading SKILL.md + SessionStart hooks (~3.6k extra input tokens)
    # when Skill/slash-commands are disabled on the intent profile.
    return (
        "Extract the faceless-explainer video intent from the inlined source text "
        "below into a single JSON object (autonomous mode — no questions, no tools, "
        "no files to read or write).\n\n"
        "Required string fields (use the SAME language as the source text):\n"
        '- "message": one-sentence core thesis / takeaway the viewer will remember.\n'
        '- "angle": teaching perspective and tone (e.g. counterintuitive breakdown, '
        "practical checklist, cautionary story).\n"
        '- "audience": target viewer persona and knowledge level.\n'
        '- "name": concise video title (<= 15 chars in CJK or 2-5 words in English).\n'
        '- "summary": 2-3 sentence executive summary of what the video covers.\n'
        "Optional fields (include when supported by the source):\n"
        '- "arc": best-fit narrative structure (`concept-explainer`, `how-to-process`, '
        '`listicle`, or `story-explainer`) plus beat flow in parentheses, e.g. '
        '"how-to-process (Hook -> Thesis -> Steps -> CTA)".\n'
        '- "customization": explicit style/aspect/duration/voice requests if present.\n'
        '- "notes": key constraints or must-keep facts/numbers from the source.\n\n'
        "Keep thinking brief (a few lines only — do not draft the JSON in thinking). "
        "Respond with ONLY the raw JSON object (no markdown fences, no prose).\n\n"
        "── source text ──\n"
        f"{content}\n"
        "── end source text ──\n"
    )


def _validate_intent(intent: dict) -> dict:
    missing = [
        k for k in INTENT_REQUIRED_FIELDS if not str(intent.get(k, "")).strip()
    ]
    if missing:
        raise ValueError(f"intent missing required fields: {missing}")
    return intent


def _parse_intent_json(text: str) -> dict:
    """Locate and validate the JSON object in the model's free-text reply."""
    if not text:
        raise ValueError("claude identify-intent returned no text")
    stripped = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", stripped, re.DOTALL)
    if fence:
        stripped = fence.group(1).strip()
    # Clean fast path: the whole reply is one JSON object.
    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            return _validate_intent(obj)
    except json.JSONDecodeError:
        pass
    # Fallback: scan for the first `{...}` that decodes to an object
    # (the model may have wrapped the JSON in prose).
    decoder = json.JSONDecoder()
    for i, ch in enumerate(stripped):
        if ch != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(stripped, i)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return _validate_intent(obj)
    raise ValueError(f"no JSON object found in intent reply: {text[:300]}")


def identify_intent(
    output_file: str,
    content: str,
    logger: logging.Logger,
) -> dict:
    """
    Extract intent from ``content`` via claude in no-tools mode and write the JSON.

    ``content`` must already be the full source text (caller converts uri/upload
    to text before invoking). ``output_file`` is the full path of the intent
    JSON. The intent profile denies Write/Edit/Bash/Read, so the model replies
    with the JSON as plain text — one request, no tool round-trips — and this
    function parses, validates, and writes the file. Raises on CLI failure or
    invalid/empty output.
    """
    work_dir = os.path.dirname(output_file) or "."
    os.makedirs(work_dir, exist_ok=True)
    # Avoid accepting a stale file if a previous run left one behind.
    if os.path.isfile(output_file):
        os.remove(output_file)

    prompt = _build_identify_intent_prompt(content)
    rc, result_text = run_claude_result(work_dir, prompt, logger, skill="intent")
    if rc != 0:
        raise RuntimeError(f"claude identify-intent failed rc:{rc}")

    intent = _parse_intent_json(result_text)
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(intent, f, ensure_ascii=False, indent=2)
    return intent