#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Set, Dict, Optional

SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")


def is_sha256(s: str) -> bool:
    return bool(SHA256_RE.fullmatch(s.strip()))


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def read_lines(path: Path) -> List[str]:
    if not path.exists():
        return []
    return [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]


def write_lines(path: Path, lines: Iterable[str]) -> None:
    out = "\n".join(lines)
    path.write_text(out + ("\n" if out else ""), encoding="utf-8")


def append_unique_stable(path: Path, items: Iterable[str]) -> None:
    existing_lines = read_lines(path)
    existing_set = set(existing_lines)
    new_lines = list(existing_lines)
    for it in items:
        it = it.strip().lower()
        if it and it not in existing_set:
            existing_set.add(it)
            new_lines.append(it)
    write_lines(path, new_lines)


def run(cmd: List[str], cwd: Path, check: bool = True, env: Optional[dict] = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True, check=check, env=env)


def ensure_git_repo(cwd: Path) -> None:
    try:
        run(["git", "rev-parse", "--show-toplevel"], cwd=cwd)
    except subprocess.CalledProcessError as e:
        raise SystemExit(
            f"Error: {cwd} does not look like a git repo (git rev-parse failed).\n"
            f"stdout:\n{e.stdout}\nstderr:\n{e.stderr}"
        )


def git_commit_subjects(cwd: Path, env: Optional[dict] = None) -> List[str]:
    cp = run(["git", "log", "--pretty=%s"], cwd=cwd, env=env)
    return [ln.strip() for ln in cp.stdout.splitlines() if ln.strip()]


def iter_apks(root: Path, max_size_bytes: int) -> Iterable[Path]:
    for p in root.rglob("*.apk"):
        if p.is_file():
            try:
                if p.stat().st_size <= max_size_bytes:
                    yield p
            except FileNotFoundError:
                pass


@dataclass
class ApkRecord:
    path: Path
    sha256: str


def normalize_apk_name(apk: Path, dry_run: bool = False) -> ApkRecord:
    stem = apk.stem
    if is_sha256(stem):
        return ApkRecord(path=apk, sha256=stem.lower())

    h = sha256_file(apk)
    target = apk.with_name(f"{h}.apk")

    if target.resolve() == apk.resolve():
        return ApkRecord(path=apk, sha256=h)

    if target.exists():
        existing_hash = sha256_file(target)
        if existing_hash.lower() != h.lower():
            raise RuntimeError(
                f"Refusing to overwrite existing {target} (hash mismatch). "
                f"source={apk} hash={h}, existing_hash={existing_hash}"
            )
        if not dry_run:
            apk.unlink()
        return ApkRecord(path=target, sha256=h)

    if not dry_run:
        apk.rename(target)

    return ApkRecord(path=target, sha256=h)


def subtract_pending(pending_path: Path, uploaded_path: Path) -> None:
    uploaded = set(read_lines(uploaded_path))
    remaining = [h for h in read_lines(pending_path) if h.lower() not in uploaded]
    write_lines(pending_path, remaining)


def find_hash_file_locations(root: Path, max_size_bytes: int) -> Dict[str, Path]:
    mapping: Dict[str, Path] = {}
    for apk in iter_apks(root, max_size_bytes=max_size_bytes):
        stem = apk.stem
        if is_sha256(stem):
            key = stem.lower()
            if key not in mapping:
                mapping[key] = apk
    return mapping


def git_add_and_commit(hash_value: str, file_path: Path, repo_root: Path, dry_run: bool = False) -> bool:
    rel = file_path.relative_to(repo_root) if file_path.is_relative_to(repo_root) else file_path
    if dry_run:
        print(f"[dry-run] git add {rel}")
        print(f"[dry-run] git commit -m {hash_value}")
        return True

    try:
        run(["git", "add", str(rel)], cwd=repo_root, check=True)
        run(["git", "commit", "-m", hash_value], cwd=repo_root, check=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Failed to commit {hash_value} at {rel}")
        print(e.stdout)
        print(e.stderr)
        return False


def git_optimize_push(repo_root: Path, dry_run: bool = False) -> None:
    if dry_run:
        print("[dry-run] git push --set-upstream origin apks")
        return
    run(["git", "push", "--set-upstream", "origin", "apks"], cwd=repo_root, check=True)


def safe_move_to_ignore(file_path: Path, ignore_dir: Path, preferred_name: str, dry_run: bool) -> Path:
    ignore_dir.mkdir(parents=True, exist_ok=True)
    dest = ignore_dir / preferred_name
    if dest.exists():
        stem = dest.stem
        suffix = dest.suffix
        i = 2
        while True:
            candidate = ignore_dir / f"{stem}__{i}{suffix}"
            if not candidate.exists():
                dest = candidate
                break
            i += 1
    if dry_run:
        print(f"[dry-run] move {file_path} -> {dest}")
        return dest
    shutil.move(str(file_path), str(dest))
    return dest


def remove_from_pending(pending_path: Path, h: str) -> None:
    hh = h.strip().lower()
    remaining = [x for x in read_lines(pending_path) if x.strip().lower() != hh]
    write_lines(pending_path, remaining)


def build_uploaded_from_git(repo_root: Path, uploaded_path: Path) -> None:
    subjects = git_commit_subjects(repo_root)
    hashes = [s.lower() for s in subjects if is_sha256(s)]
    seen: Set[str] = set()
    ordered: List[str] = []
    for h in hashes:
        if h not in seen:
            seen.add(h)
            ordered.append(h)
    write_lines(uploaded_path, ordered)


def load_config_hashes(config_path: Path, cache_dir: Path, dry_run: bool) -> Set[str]:
    """
    Reads config JSON:
      { "repos": [ { "url": "...", "key": "./keyfile" }, ... ] }

    For each repo, clones/fetches into cache_dir and extracts SHA256 subjects.
    """
    if not config_path.exists():
        raise SystemExit(f"--config not found: {config_path}")

    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    repos = cfg.get("repos")
    if not isinstance(repos, list):
        raise SystemExit("Config must be JSON with key 'repos' as a list.")

    cache_dir.mkdir(parents=True, exist_ok=True)

    out: Set[str] = set()

    for idx, r in enumerate(repos):
        if not isinstance(r, dict):
            raise SystemExit(f"Invalid repo entry at index {idx}: must be object")
        url = r.get("url")
        key = r.get("key")
        if not isinstance(url, str) or not url.strip():
            raise SystemExit(f"Invalid/missing 'url' at repos[{idx}]")
        if not isinstance(key, str) or not key.strip():
            raise SystemExit(f"Invalid/missing 'key' at repos[{idx}]")

        url = url.strip()
        key_path = (config_path.parent / key).resolve() if not Path(key).is_absolute() else Path(key).resolve()
        if not key_path.exists():
            raise SystemExit(f"Key file does not exist for repos[{idx}]: {key_path}")

        repo_id = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        local = cache_dir / repo_id

        env = os.environ.copy()
        env["GIT_SSH_COMMAND"] = f"ssh -i {str(key_path)} -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"

        if not local.exists():
            if dry_run:
                print(f"[dry-run] git clone --mirror {url} {local}")
            else:
                run(["git", "clone", "--filter","blob:none","--no-checkout","--branch","apks", url, str(local)], cwd=cache_dir, check=True, env=env)
        else:
            if dry_run:
                print(f"[dry-run] git -C {local} fetch --all --prune")
            else:
                run(["git", "-C", str(local), "fetch", "--all", "--prune"], cwd=cache_dir, check=True, env=env)

        if dry_run:
            print(f"[dry-run] git -C {local} log --pretty=%s (extract sha256 subjects)")
            continue

        subjects = git_commit_subjects(local, env=env)
        for s in subjects:
            s = s.strip()
            if is_sha256(s):
                out.add(s.lower())

    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path("."), help="Root directory to scan recursively (default: .)")
    ap.add_argument("--pending", type=Path, default=Path("pending.txt"))
    ap.add_argument("--uploaded", type=Path, default=Path("uploaded.txt"))
    ap.add_argument("--ignore-dir", type=Path, default=Path("ignored"), help="Where to move committed/ignored APKs")
    ap.add_argument("--config", type=Path, default=Path("config.json"), help="JSON config of repos to build ignore hash set")
    ap.add_argument("--cache-dir", type=Path, default=Path(".repo_cache"), help="Local cache for config repos")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-rename", action="store_true")
    ap.add_argument("--max-size-mb", type=int, default=100, help="Skip APKs larger than this (default 100MB)")
    ap.add_argument("--every", type=int, default=20, help="git push every N commits (default 20). 0 disables push.")
    args = ap.parse_args()

    if args.every < 0:
        raise SystemExit("--every must be >= 0 (use 0 to disable pushing).")

    root = args.root.resolve()
    pending_path = (root / args.pending).resolve() if not args.pending.is_absolute() else args.pending.resolve()
    uploaded_path = (root / args.uploaded).resolve() if not args.uploaded.is_absolute() else args.uploaded.resolve()
    ignore_dir = (root / args.ignore_dir).resolve() if not args.ignore_dir.is_absolute() else args.ignore_dir.resolve()
    cache_dir = (root / args.cache_dir).resolve() if not args.cache_dir.is_absolute() else args.cache_dir.resolve()
    max_size_bytes = args.max_size_mb * 1024 * 1024

    ensure_git_repo(root)

    # Config-derived ignore hashes (from other repos)
    external_ignore_hashes: Set[str] = set()
    if args.config is not None:
        cfg_path = args.config.resolve()
        external_ignore_hashes = load_config_hashes(cfg_path, cache_dir, dry_run=args.dry_run)
        if not args.dry_run:
            print(f"Loaded {len(external_ignore_hashes)} ignore hashes from config repos.")

    # 1) Scan + normalize + build pending hashes
    hashes_found: List[str] = []
    print(f"Scanning recursively for .apk under: {root}")
    for apk in iter_apks(root, max_size_bytes=max_size_bytes):
        try:
            if args.no_rename:
                stem = apk.stem
                h = stem.lower() if is_sha256(stem) else sha256_file(apk)
                hashes_found.append(h.lower())
                print(f"  found: {apk} -> {h}")
            else:
                rec = normalize_apk_name(apk, dry_run=args.dry_run)
                hashes_found.append(rec.sha256.lower())
                if rec.path != apk:
                    print(f"  renamed: {apk} -> {rec.path.name}")
                else:
                    print(f"  ok: {apk}")
        except Exception as e:
            raise SystemExit(f"Error processing {apk}: {e}")

    if hashes_found:
        if args.dry_run:
            print(f"[dry-run] would append {len(set(hashes_found))} hashes to {pending_path}")
        else:
            pending_path.parent.mkdir(parents=True, exist_ok=True)
            append_unique_stable(pending_path, hashes_found)
    else:
        print("No APKs found.")

    # 2) Ensure uploaded.txt exists (from this repo) if missing
    if not uploaded_path.exists():
        print(f"{uploaded_path.name} does not exist; building from this repo git commit subjects...")
        if args.dry_run:
            print(f"[dry-run] would create {uploaded_path}")
        else:
            uploaded_path.parent.mkdir(parents=True, exist_ok=True)
            build_uploaded_from_git(root, uploaded_path)
    else:
        print(f"Found existing {uploaded_path.name}")

    # 3) Subtract this-repo uploaded from pending
    if pending_path.exists():
        print(f"Subtracting uploaded hashes from {pending_path.name}...")
        if args.dry_run:
            pending_set = set(read_lines(pending_path))
            uploaded_set = set(read_lines(uploaded_path))
            print(f"[dry-run] pending: {len(pending_set)}, uploaded: {len(uploaded_set)}, remaining: {len(pending_set - uploaded_set)}")
        else:
            subtract_pending(pending_path, uploaded_path)
    else:
        print(f"{pending_path.name} does not exist; nothing to commit.")
        return

    pending_hashes = read_lines(pending_path)
    if not pending_hashes:
        print("No pending hashes left. Done.")
        return

    # Map hashes to files
    hash_to_path = find_hash_file_locations(root, max_size_bytes=max_size_bytes)

    # 4) Commit loop + external ignore handling + move-to-ignore
    commits_since_push = 0
    total_commits = 0

    print(f"Processing {len(pending_hashes)} pending hash(es)... (push every {args.every if args.every else 'disabled'})")
    for h in list(pending_hashes):
        hh = h.strip().lower()
        if not is_sha256(hh):
            print(f"  skip invalid pending entry: {h}")
            remove_from_pending(pending_path, hh) if not args.dry_run else None
            continue

        file_path = hash_to_path.get(hh)
        if file_path is None:
            print(f"  missing {hh}.apk under {root} (skipping)")
            if not args.dry_run:
                remove_from_pending(pending_path, hh)
            continue

        # If hash exists in external ignore set => no commit, just move to ignore folder
        if hh in external_ignore_hashes:
            print(f"  ignore (external repo match): {hh} -> move to {ignore_dir}")
            safe_move_to_ignore(file_path, ignore_dir, preferred_name=f"{hh}.apk", dry_run=args.dry_run)
            if not args.dry_run:
                remove_from_pending(pending_path, hh)
            continue

        # Commit
        print(f"  commit: {hh} ({file_path.relative_to(root)})")
        ok = git_add_and_commit(hh, file_path, root, dry_run=args.dry_run)
        if not ok:
            continue

        total_commits += 1
        commits_since_push += 1

        # Flag committed: move apk to ignore dir
        print(f"  flagged (committed): {hh} -> move to {ignore_dir}")
        safe_move_to_ignore(file_path, ignore_dir, preferred_name=f"{hh}.apk", dry_run=args.dry_run)

        # Remove from pending
        if args.dry_run:
            print(f"[dry-run] would remove {hh} from {pending_path.name}")
        else:
            remove_from_pending(pending_path, hh)

        # Push cadence
        if args.every and commits_since_push >= args.every:
            print(f"  pushing after {commits_since_push} commits...")
            git_optimize_push(root, dry_run=args.dry_run)
            commits_since_push = 0

    # Final push
    if args.every and commits_since_push > 0:
        print(f"Final push ({commits_since_push} commits since last push)...")
        git_optimize_push(root, dry_run=args.dry_run)

    print(f"Done. Total commits: {total_commits}")


if __name__ == "__main__":
    main()
