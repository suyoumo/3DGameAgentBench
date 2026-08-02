#!/usr/bin/env python3
"""bundle_ws_git.py — 把实验产物里的裸仓库 ws.git 折成单文件 ws.bundle。

为什么：run_probe / run_experiment / run_change_experiment 把 GIT_DIR 指到
`<out>/ws.git`（故意放在 workspace 外，这样 .git 不会进判官视野）。跑完之后
没有任何代码再读它——三处引用都只是写。但它作为**嵌套裸仓库**被外层仓库逐文件
跟踪：1391 个文件（hooks 样例、松散 object、logs/HEAD、index），每跑一次实验
就换一批，git status 里长期一片噪声，review diff 时根本看不见真正的改动。

bundle 是 git 原生格式，`git clone ws.bundle` / `git log --all` 直接可用，
检查点历史一位不差，体积还小一半左右。

用法：
  .venv/bin/python scripts/bundle_ws_git.py              # 只报告，不动文件
  .venv/bin/python scripts/bundle_ws_git.py --apply      # 打 bundle 并删掉 ws.git
  .venv/bin/python scripts/bundle_ws_git.py --apply --keep-dir   # 打 bundle 但保留目录

安全措施（--apply 时逐个仓库执行，任一步失败就跳过该仓库、保留原目录）：
  1. bundle create --all
  2. git bundle verify（确认 "complete history"）
  3. 克隆出来，逐位比对 rev-list 的 commit SHA / tree SHA / 作者 / 时间戳 / 信息
  4. 逐个 commit 比对 ls-tree -r（文件内容层面）
  只有 3、4 全过才 rm -rf ws.git。

跳过正在被写的仓库：目录 mtime 在 --hot-minutes（默认 20）分钟内的一律不动，
避免把正在跑的实验的 GIT_DIR 抽走。
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def git(*args: str, git_dir: Path | None = None) -> subprocess.CompletedProcess:
    cmd = ["git"]
    if git_dir is not None:
        cmd += [f"--git-dir={git_dir}"]
    cmd += list(args)
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)


def fingerprint(git_dir: Path) -> tuple[str, dict[str, str]]:
    """(整体历史指纹, {commit: 该 commit 的文件树指纹})。"""
    r = git("rev-list", "--all", "--format=%H %T %an %ae %at %ct %s", git_dir=git_dir)
    if r.returncode != 0:
        raise RuntimeError(f"rev-list 失败: {r.stderr.strip()}")
    history = r.stdout
    commits = git("rev-list", "--all", git_dir=git_dir).stdout.split()
    trees = {}
    for c in commits:
        t = git("ls-tree", "-r", c, git_dir=git_dir)
        if t.returncode != 0:
            raise RuntimeError(f"ls-tree {c[:7]} 失败: {t.stderr.strip()}")
        trees[c] = t.stdout
    return history, trees


def verify_bundle(bundle: Path, original: Path) -> str | None:
    """还原 bundle 并与原仓库逐位比对。返回 None 表示一致，否则返回不一致原因。"""
    v = git("bundle", "verify", str(bundle))
    if v.returncode != 0:
        return f"bundle verify 失败: {v.stderr.strip()}"
    if "complete history" not in v.stdout:
        return f"bundle 历史不完整: {v.stdout.strip()[:200]}"

    with tempfile.TemporaryDirectory() as td:
        clone = Path(td) / "rt.git"
        c = git("clone", "--quiet", "--bare", str(bundle), str(clone))
        if c.returncode != 0:
            return f"从 bundle 克隆失败: {c.stderr.strip()}"
        try:
            want_hist, want_trees = fingerprint(original)
            got_hist, got_trees = fingerprint(clone)
        except RuntimeError as e:
            return str(e)
        if want_hist != got_hist:
            return "提交历史不一致（SHA/作者/时间戳/信息）"
        if set(want_trees) != set(got_trees):
            missing = set(want_trees) - set(got_trees)
            return f"commit 集合不一致，缺 {len(missing)} 个"
        for c_sha, tree in want_trees.items():
            if got_trees[c_sha] != tree:
                return f"commit {c_sha[:7]} 的文件树不一致"
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的打 bundle（默认只报告）")
    ap.add_argument("--keep-dir", action="store_true",
                    help="打完 bundle 保留 ws.git 目录（只是为了让 gitignore 生效）")
    ap.add_argument("--hot-minutes", type=int, default=20,
                    help="mtime 在这个分钟数内的 ws.git 视为正在使用，跳过（默认 20）")
    args = ap.parse_args()

    dirs = sorted(p for p in ROOT.rglob("ws.git")
                  if p.is_dir() and ".venv" not in p.parts)
    if not dirs:
        print("没找到 ws.git")
        return 0

    now = time.time()
    total_before = total_after = 0
    done = skipped = failed = 0

    for d in dirs:
        rel = d.relative_to(ROOT)
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        nfiles = sum(1 for f in d.rglob("*") if f.is_file())
        age_min = (now - d.stat().st_mtime) / 60
        total_before += size

        if age_min < args.hot_minutes:
            print(f"⏳ 跳过 {rel}  （{age_min:.0f} 分钟前刚写过，可能正在跑）")
            skipped += 1
            continue

        heads = git("show-ref", git_dir=d)
        if heads.returncode != 0 or not heads.stdout.strip():
            print(f"⚠️  跳过 {rel}  （没有 ref，空仓库？）")
            skipped += 1
            continue
        ncommits = len(git("rev-list", "--all", git_dir=d).stdout.split())

        bundle = d.parent / "ws.bundle"
        if not args.apply:
            print(f"· {rel}  {nfiles} 文件 / {size/1024:.0f}KB / {ncommits} 提交 → {bundle.name}")
            continue

        b = git("bundle", "create", str(bundle), "--all", git_dir=d)
        if b.returncode != 0:
            print(f"❌ {rel}  bundle create 失败: {b.stderr.strip()[:120]}")
            failed += 1
            continue

        why = verify_bundle(bundle, d)
        if why:
            print(f"❌ {rel}  校验不通过，保留原目录：{why}")
            bundle.unlink(missing_ok=True)
            failed += 1
            continue

        bsize = bundle.stat().st_size
        total_after += bsize
        if args.keep_dir:
            print(f"✅ {rel}  → ws.bundle  {size/1024:.0f}KB→{bsize/1024:.0f}KB "
                  f"（{ncommits} 提交，已校验；目录保留）")
        else:
            shutil.rmtree(d)
            print(f"✅ {rel}  → ws.bundle  {size/1024:.0f}KB→{bsize/1024:.0f}KB "
                  f"（{ncommits} 提交，已逐位校验后删除目录）")
        done += 1

    print()
    if not args.apply:
        print(f"共 {len(dirs)} 个 ws.git，{total_before/1024/1024:.1f}MB。"
              f"加 --apply 执行（会逐个校验 bundle 能完整还原后才删目录）。")
    else:
        print(f"完成 {done} 个，跳过 {skipped} 个，失败 {failed} 个。"
              + (f"  {total_before/1024/1024:.1f}MB → {total_after/1024/1024:.1f}MB"
                 if total_after else ""))
        if done:
            print("恢复某个实验的检查点历史：git clone <path>/ws.bundle ws && git -C ws log --all")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
