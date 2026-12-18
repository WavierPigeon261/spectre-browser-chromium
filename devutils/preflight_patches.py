#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fast patch preflight for Spectre Browser.

Builds a sparse Chromium source tree containing only the files touched by the
upstream ungoogled-chromium patches and our Windows patches, then applies the
patches in the same order and with the same flags as build.py. A broken patch
fails here in minutes instead of hours into a CI build.

Also runs quick repo sanity checks (series entries exist, bundled extension
versions match assets/extensions/downloads.ini, branding assets exist).

Usage (Linux CI or Windows with Git for Windows' patch.exe):
    python devutils/preflight_patches.py
    python devutils/preflight_patches.py --sanity-only

This is a check only; it never touches build/src.
"""

import argparse
import ast
import base64
import configparser
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM = ROOT / 'ungoogled-chromium'
GITILES = 'https://chromium.googlesource.com/chromium/src'
PATCH_FLAGS = ['-p1', '--ignore-whitespace', '--forward', '--no-backup-if-mismatch']
BUNDLED_PATCH = 'windows-bundled-extensions.patch'
REQUIRED_ASSETS = (
    'assets/branding/fonts/Poppins-Bold.ttf',
    'assets/branding/fonts/OFL.txt',
    'assets/branding/icons/windows/SpectreBrowser.ico',
)

_errors = []
_warnings = []


def error(msg):
    _errors.append(msg)
    print(f'ERROR: {msg}', flush=True)


def warn(msg):
    _warnings.append(msg)
    print(f'WARNING: {msg}', flush=True)


def gh_group(title):
    """Collapsible log group on GitHub Actions; plain header elsewhere."""
    if os.environ.get('GITHUB_ACTIONS'):
        print(f'::group::{title}', flush=True)
    else:
        print(f'\n== {title}', flush=True)


def gh_endgroup():
    if os.environ.get('GITHUB_ACTIONS'):
        print('::endgroup::', flush=True)


# ---------------------------------------------------------------- patch parsing

def parse_series(series_path):
    """Same format as ungoogled-chromium utils/patches.py: one path per line, # comments."""
    entries = []
    for line in series_path.read_text(encoding='utf-8').splitlines():
        line = line.split('#', 1)[0].strip()
        if line:
            entries.append(line)
    return entries


def _strip_p1(path):
    path = path.split('\t', 1)[0].strip()
    if path == '/dev/null':
        return None
    return path.split('/', 1)[1] if '/' in path else path


def split_patch(text):
    """Returns a list of (old_path, new_path, section_text); paths are None for /dev/null."""
    lines = text.replace('\r\n', '\n').split('\n')
    sections = []
    start = None
    for i, line in enumerate(lines):
        if line.startswith('--- ') and i + 1 < len(lines) and lines[i + 1].startswith('+++ '):
            if start is not None:
                sections.append(start + (lines[start[2]:i],))
            start = (_strip_p1(line[4:]), _strip_p1(lines[i + 1][4:]), i)
    if start is not None:
        sections.append(start + (lines[start[2]:],))
    return [(old, new, '\n'.join(body).rstrip('\n') + '\n') for old, new, _, body in sections]


# ---------------------------------------------------------------- sanity checks

def check_series_entries(series):
    for patches_dir, entries in series:
        for entry in entries:
            if not (patches_dir / entry).is_file():
                error(f'{patches_dir.relative_to(ROOT)}/series lists missing file: {entry}')


def check_bundled_extension_versions():
    patch = ROOT / 'patches/ungoogled-chromium/windows' / BUNDLED_PATCH
    ini_path = ROOT / 'assets/extensions/downloads.ini'
    if not patch.is_file() or not ini_path.is_file():
        error(f'cannot check extension versions: missing {patch.name} or {ini_path.name}')
        return
    ini = configparser.ConfigParser()
    ini.read(ini_path, encoding='utf-8')
    found = 0
    for _, new, body in split_patch(patch.read_text(encoding='utf-8')):
        if not new or not re.fullmatch(
                r'chrome/browser/extensions/default_extensions/[a-p]{32}\.json', new):
            continue
        added = '\n'.join(l[1:] for l in body.splitlines()[2:] if l.startswith('+'))
        try:
            manifest = json.loads(added)
        except json.JSONDecodeError as exc:
            error(f'{BUNDLED_PATCH}: {new} is not valid JSON ({exc})')
            continue
        crx = manifest.get('external_crx', '')
        version = manifest.get('external_version', '')
        # Convention: downloads.ini section == CRX file name, lower-cased, minus .crx
        section = crx.lower().removesuffix('.crx')
        found += 1
        if section not in ini:
            error(f'{BUNDLED_PATCH}: {new} names {crx}, but downloads.ini has no [{section}]')
        elif ini[section].get('version') != version:
            error(f'{BUNDLED_PATCH}: {new} external_version {version} != '
                  f'downloads.ini [{section}] version {ini[section].get("version")}')
        else:
            print(f'  ok: {crx} {version}')
    if not found:
        error(f'{BUNDLED_PATCH}: found no <id>.json external manifests')


def check_assets():
    for rel in REQUIRED_ASSETS:
        if not (ROOT / rel).is_file():
            error(f'missing required asset: {rel}')


# ---------------------------------------------------------------- sparse fetch

def _eval_deps_node(node):
    """Evaluates the tiny subset of Python used by Chromium's DEPS without exec()."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Dict):
        return {_eval_deps_node(k): _eval_deps_node(v) for k, v in zip(node.keys, node.values)}
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_deps_node(e) for e in node.elts]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _eval_deps_node(node.left), _eval_deps_node(node.right)
        return left + right if isinstance(left, str) and isinstance(right, str) else None
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args:
        arg = _eval_deps_node(node.args[0])
        if node.func.id == 'Var':
            return '{%s}' % arg
        if node.func.id == 'Str':
            return arg
    return None


def load_deps_repos(version, fetch_text):
    """Maps 'third_party/foo' -> (repo_url, revision) for git deps in DEPS."""
    tree = ast.parse(fetch_text(f'{GITILES}/+/refs/tags/{version}/DEPS?format=TEXT'))
    assigned = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
            assigned[stmt.targets[0].id] = _eval_deps_node(stmt.value)
    variables = {k: v for k, v in (assigned.get('vars') or {}).items() if isinstance(v, str)}
    repos = {}
    for path, spec in (assigned.get('deps') or {}).items():
        url = spec.get('url') if isinstance(spec, dict) else spec
        if not isinstance(url, str) or (isinstance(spec, dict) and spec.get('dep_type', 'git') != 'git'):
            continue
        try:
            url = url.format(**variables)
        except (KeyError, IndexError, ValueError):
            continue
        if '@' not in url or not path.startswith('src/'):
            continue
        repo, rev = url.rsplit('@', 1)
        repos[path[len('src/'):]] = (repo, rev)
    return repos


_throttle_lock = threading.Lock()
_throttle_until = 0.0


def _wait_for_throttle():
    while True:
        with _throttle_lock:
            delay = _throttle_until - time.monotonic()
        if delay <= 0:
            return
        time.sleep(delay)


def _throttle(seconds):
    """Pauses every download worker, since gitiles rate-limits per client."""
    global _throttle_until
    with _throttle_lock:
        _throttle_until = max(_throttle_until, time.monotonic() + seconds)


def _http_get(url, attempts=10):
    """Returns the body, or None on 404. Retries rate limits and transient errors."""
    for attempt in range(attempts):
        _wait_for_throttle()
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'spectre-patch-preflight'})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise
            retry_after = exc.headers.get('Retry-After', '') if exc.headers else ''
            wait = int(retry_after) if retry_after.isdigit() else min(60, 2 ** (attempt + 1))
            if exc.code == 429:
                _throttle(wait)
            else:
                time.sleep(wait)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == attempts - 1:
                raise
            time.sleep(min(60, 2 ** (attempt + 1)))
    return None


def resolve_source_url(path, version, repos):
    """Picks the repo that owns `path` (longest DEPS prefix wins, else chromium/src)."""
    best = None
    for prefix in repos:
        if (path == prefix or path.startswith(prefix + '/')) and (not best or len(prefix) > len(best)):
            best = prefix
    if best is None:
        return f'{GITILES}/+/refs/tags/{version}/{path}?format=TEXT'
    repo, rev = repos[best]
    if 'googlesource.com' not in repo:
        return None  # not gitiles; can't fetch a single file
    sub = path[len(best) + 1:]
    return f'{repo}/+/{rev}/{sub}?format=TEXT'


def fetch_sources(paths, version, cache_dir, work_dir, jobs):
    """Copies each path into work_dir, downloading into cache_dir when missing.

    Returns the set of paths that could not be fetched."""
    cache = cache_dir / version
    miss_index = cache / '.missing.json'
    known_missing = set(json.loads(miss_index.read_text())) if miss_index.is_file() else set()

    def fetch_text(url):
        data = _http_get(url)
        if data is None:
            raise RuntimeError(f'not found: {url}')
        return base64.b64decode(data).decode('utf-8')

    to_download = [p for p in paths if not (cache / p).is_file() and p not in known_missing]
    print(f'  {len(paths)} files needed, {len(paths) - len(to_download)} cached, '
          f'{len(to_download)} to download', flush=True)

    unfetchable = set(p for p in paths if p in known_missing)
    if to_download:
        repos = load_deps_repos(version, fetch_text)

        def download(path):
            url = resolve_source_url(path, version, repos)
            if url is None:
                return path, None
            data = _http_get(url)
            if data is None:
                return path, None
            target = cache / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(base64.b64decode(data))
            return path, True

        done = 0
        try:
            with ThreadPoolExecutor(max_workers=jobs) as pool:
                for path, ok in pool.map(download, to_download):
                    done += 1
                    if not ok:
                        unfetchable.add(path)
                    if done % 100 == 0:
                        print(f'  downloaded {done}/{len(to_download)}', flush=True)
        except (urllib.error.URLError, OSError) as exc:
            # Files fetched so far stay cached, so a rerun resumes from here.
            sys.exit(f'ERROR: downloading Chromium sources failed after retries: {exc}. '
                     f'This is a network/rate-limit problem, not a patch problem; rerun.')
        cache.mkdir(parents=True, exist_ok=True)
        miss_index.write_text(json.dumps(sorted(unfetchable), indent=1))

    for path in paths:
        if path in unfetchable:
            continue
        target = work_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cache / path, target)
    return unfetchable


# ---------------------------------------------------------------- apply

def find_patch_bin(explicit):
    if explicit:
        return explicit
    found = shutil.which('patch')
    if found:
        return found
    git = shutil.which('git')
    if git:  # Git for Windows: <root>\cmd\git.exe -> <root>\usr\bin\patch.exe
        candidate = Path(git).resolve().parent.parent / 'usr' / 'bin' / 'patch.exe'
        if candidate.is_file():
            return str(candidate)
    sys.exit('ERROR: GNU patch not found. Install it or pass --patch-bin.')


def report_failure(patch_name, output, work_dir):
    current = None
    failures = []
    for line in output.splitlines():
        m = re.match(r"(?:patching|checking) file '?(.+?)'?$", line)
        if m:
            current = m.group(1)
            continue
        m = re.match(r'Hunk #(\d+) FAILED', line)
        if m:
            failures.append((current, f'hunk #{m.group(1)} failed'))
        elif 'Reversed (or previously applied) patch detected' in line:
            failures.append((current, 'already applied (reversed patch detected)'))
        elif "can't find file to patch" in line:
            failures.append((current, "target file not found"))
        elif 'malformed patch at line' in line:
            m = re.search(r'malformed patch at line (\d+): (.*)', line)
            where = f'patch line {m.group(1)}' if m else 'unknown line'
            failures.append((current, f'is malformed at {where} (check the @@ line counts of '
                                      f'the hunk before it)'))
    print(output.rstrip())
    for path, _ in failures:
        rej = work_dir / f'{path}.rej' if path else None
        if rej and rej.is_file():
            print(f'--- rejected hunks for {path} ---')
            print(rej.read_text(encoding='utf-8', errors='replace').rstrip())
    if not failures:
        failures.append((None, 'patch exited with an error'))
    for path, what in failures:
        error(f'{patch_name} {what} on {path or "?"}')


def apply_all(patch_files, work_dir, patch_bin, skipped_paths):
    fuzzed = []
    for index, patch_path in enumerate(patch_files, 1):
        text = patch_path.read_text(encoding='utf-8')
        sections = split_patch(text)
        drop = [s for s in sections if (s[0] in skipped_paths or s[1] in skipped_paths)
                and s[0] is not None]
        tmp = None
        source = patch_path
        if drop:
            for old, new, _ in drop:
                warn(f'{patch_path.name}: skipped section for unfetchable {old or new}')
            keep = [s[2] for s in sections if s not in drop]
            if not keep:
                continue
            tmp = tempfile.NamedTemporaryFile('w', suffix='.patch', delete=False, encoding='utf-8')
            tmp.write(''.join(keep))
            tmp.close()
            source = Path(tmp.name)
        cmd = [patch_bin, *PATCH_FLAGS, '-i', str(source), '-d', str(work_dir)]
        result = subprocess.run(cmd, capture_output=True, text=True, errors='replace')
        if tmp:
            os.unlink(tmp.name)
        output = result.stdout + result.stderr
        if result.returncode != 0:
            gh_group(f'FAILED {patch_path.name}')
            report_failure(patch_path.name, output, work_dir)
            gh_endgroup()
            return False
        for line in output.splitlines():
            if 'with fuzz' in line:
                fuzzed.append(f'{patch_path.name}: {line.strip()}')
        print(f'  [{index}/{len(patch_files)}] {patch_path.name}', flush=True)
    for line in fuzzed:
        warn(f'applied with fuzz (check context): {line}')
    return True


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--cache-dir', type=Path, default=ROOT / 'build' / 'preflight_cache',
                        help='Where downloaded Chromium files are cached (default: %(default)s)')
    parser.add_argument('--work-dir', type=Path, default=ROOT / 'build' / 'preflight_tree',
                        help='Sparse tree to patch; wiped on every run (default: %(default)s)')
    parser.add_argument('--jobs', type=int, default=6,
                        help='Parallel downloads (gitiles rate-limits above ~8)')
    parser.add_argument('--patch-bin', help='Path to GNU patch')
    parser.add_argument('--sanity-only', action='store_true',
                        help='Only run repo sanity checks; no download or apply')
    args = parser.parse_args()
    started = time.monotonic()

    upstream_dir = UPSTREAM / 'patches'
    ours_dir = ROOT / 'patches'
    if not (upstream_dir / 'series').is_file():
        sys.exit('ERROR: ungoogled-chromium submodule is missing. '
                 'Run: git submodule update --init ungoogled-chromium')
    series = [(upstream_dir, parse_series(upstream_dir / 'series')),
              (ours_dir, parse_series(ours_dir / 'series'))]

    gh_group('Sanity checks')
    check_series_entries(series)
    check_bundled_extension_versions()
    check_assets()
    gh_endgroup()

    if not args.sanity_only and not _errors:
        version = (UPSTREAM / 'chromium_version.txt').read_text().strip()
        patch_files = [d / e for d, entries in series for e in entries]

        gh_group(f'Sparse Chromium {version} tree')
        needed, created = [], set()
        seen = set()
        for patch_path in patch_files:
            for old, new, _ in split_patch(patch_path.read_text(encoding='utf-8')):
                if old is None and new:
                    created.add(new)
                    seen.add(new)
                for p in (old, new):
                    if p and p not in seen:
                        seen.add(p)
                        needed.append(p)
        unfetchable = fetch_sources(needed, version, args.cache_dir,
                                    _reset(args.work_dir), args.jobs)
        for path in sorted(unfetchable):
            warn(f'could not fetch {path} (not in chromium/src or a git DEPS repo, e.g. a '
                 f'downloads.ini archive); its patch sections are skipped')
        gh_endgroup()

        gh_group('Apply patches (upstream series, then ours)')
        apply_all(patch_files, args.work_dir, find_patch_bin(args.patch_bin), unfetchable)
        gh_endgroup()

    elapsed = time.monotonic() - started
    print(f'\nPreflight finished in {elapsed:.0f}s: '
          f'{len(_errors)} error(s), {len(_warnings)} warning(s)')
    if _errors:
        for msg in _errors:
            print(f'::error::{msg}' if os.environ.get('GITHUB_ACTIONS') else f'  - {msg}')
        sys.exit(1)


def _reset(path):
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    return path


if __name__ == '__main__':
    main()
