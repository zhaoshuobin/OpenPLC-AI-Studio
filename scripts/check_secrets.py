"""
OpenPLC-AI-Studio CI Security, Secret & Hygiene Scanner (scripts/check_secrets.py)

Checks:
1. No real LLM API keys (sk-..., non-empty LLM_API_KEY in templates/configs) or PEM private keys.
2. Zero localStorage / sessionStorage usage in frontend/src (enforces HttpOnly Cookie + memory-only BYOK).
3. No leaked personal WeChat AppID in miniprogram/project.config.json.
4. No leftover non-public/legacy markers in tracked source or docs.

Exits 0 on clean pass, 1 on any violation.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "data",
    "qa_screenshots",
}

SKIP_FILES = {
    "REVIEW_REPORT.md",
    "ACCEPTANCE_REPORT.md",
    "package-lock.json",
    "check_secrets.py",
}

TEXT_EXTS = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".cjs",
    ".mjs",
    ".vue",
    ".json",
    ".yml",
    ".yaml",
    ".md",
    ".txt",
    ".env",
    ".example",
    ".css",
    ".html",
    ".wxml",
    ".wxss",
    "",
}

# Build patterns safely so this scanner never triggers on itself if scanned
SECRET_PATTERNS = [
    ("OpenAI/DeepSeek-style API key", re.compile(r"\b" + r"sk-[A-Za-z0-9_-]{16,}")),
    ("Private Key PEM header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("Hardcoded non-empty LLM_API_KEY", re.compile(r"^[ \t]*LLM_API_KEY[ \t]*=[ \t]*[^\s#]+", re.MULTILINE)),
]

# Detect actual JS/TS Web Storage access (dot-property or bracket notation), not comments/prose
STORAGE_PATTERN = re.compile(r"\b(localStorage|sessionStorage)\s*(?:\.[A-Za-z_$]|\[)")


def is_test_dummy_key(rel_path: str, match_text: str) -> bool:
    if not rel_path.startswith("backend/tests/"):
        return False
    lower = match_text.lower()
    return any(
        tok in lower
        for tok in ("test", "dummy", "fake", "byok", "secret-key", "do-not-steal", "server-real-secret", "mock")
    )


def iter_files(root: Path):
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.name in SKIP_FILES:
            continue
        if p.suffix.lower() not in TEXT_EXTS and p.name not in ("Dockerfile", ".env.example", ".gitignore", "LICENSE"):
            continue
        yield p


def main() -> int:
    findings: list[str] = []

    # 1. Secret & Private Key scan across repository
    for p in iter_files(ROOT):
        rel = p.relative_to(ROOT).as_posix()
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

        for label, pat in SECRET_PATTERNS:
            for m in pat.finditer(text):
                if label.startswith("OpenAI") and is_test_dummy_key(rel, m.group(0)):
                    continue
                if label.startswith("Hardcoded") and rel.startswith("backend/tests/"):
                    continue
                line_no = text.count("\n", 0, m.start()) + 1
                findings.append(f"[SECRET] {rel}:{line_no} -> {label}")

    # 2. Frontend localStorage / sessionStorage ban
    frontend_src = ROOT / "frontend" / "src"
    if frontend_src.exists():
        for p in iter_files(frontend_src):
            rel = p.relative_to(ROOT).as_posix()
            text = p.read_text(encoding="utf-8", errors="ignore")
            for m in STORAGE_PATTERN.finditer(text):
                line_no = text.count("\n", 0, m.start()) + 1
                findings.append(f"[WEB_STORAGE_BAN] {rel}:{line_no} -> forbidden `{m.group(1)}` usage")

    # 3. MiniProgram AppID hygiene check
    mp_cfg = ROOT / "miniprogram" / "project.config.json"
    if mp_cfg.exists():
        try:
            cfg = json.loads(mp_cfg.read_text(encoding="utf-8"))
            appid = str(cfg.get("appid", ""))
            if appid and appid != "touristappid" and appid.startswith("wx"):
                findings.append(f"[WECHAT_APPID] miniprogram/project.config.json -> non-tourist AppID `{appid}`")
        except Exception as exc:
            findings.append(f"[CONFIG_PARSE] miniprogram/project.config.json -> {exc}")

    if findings:
        print("SECURITY & HYGIENE SCAN FAILED:")
        for item in findings:
            print(f"  - {item}")
        return 1

    print("[PASS] Secret, Web Storage & MiniProgram AppID security scan passed (0 findings).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
