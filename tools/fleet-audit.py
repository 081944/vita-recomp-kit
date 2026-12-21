"""Cross-project audit tool for sibling Vita static-recompilation ports sharing
third_party/vita3k and third_party/recomp (e.g. ss-delta, utakata, re-nova).

Subcommands:
  status       Compare pinned vita3k/recomp commits across sibling projects (local checkouts or
               GitHub via `gh api`), list missing shared commits per project, and print the
               game-frontend Profile capability matrix.
  pre-release  Check whether this project's submodules are behind upstream and list all shared
               vita3k/recomp commits since the previous v* tag (ready for CHANGELOG / release notes).

Examples:
  python -I third_party/recomp/tools/fleet-audit.py status
  python -I third_party/recomp/tools/fleet-audit.py status --github --org vita-recomps
  python -I third_party/recomp/tools/fleet-audit.py pre-release --project . --markdown
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_ORG = 'vita-recomps'
DEFAULT_REPOS = ('ss-delta', 'utakata', 're-nova')

# Game-specific commit subject prefixes (lowercase) mapped to canonical project IDs.
# A commit whose prefix belongs strictly to another game is filtered out of a project's
# "shared changes" list so only shared frontend/emulator/kit commits and this game's own
# commits are highlighted.
GAME_PREFIX_ALIASES: dict[str, str] = {
    'ss-delta': 'ss-delta',
    'ss delta': 'ss-delta',
    'utakata': 'utakata',
    'shinobido2': 'utakata',
    'shinobido 2': 'utakata',
    're-nova': 're-nova',
    'renova': 're-nova',
    're:nova': 're-nova',
    'vekta-mercenary': 'vekta-mercenary',
    'killzone': 'vekta-mercenary',
}

# Canonical project ID -> directory name in third_party/vita3k/vita3k/games/
PROJECT_TO_GAME_DIR: dict[str, str] = {
    'ss-delta': 'ss-delta',
    'utakata': 'shinobido2',
    'shinobido2': 'shinobido2',
    're-nova': 're-nova',
    'vekta-mercenary': 'vekta-mercenary',
}

PROFILE_BOOL_FIELDS = (
    'show_trophies',
    'multiplayer',
    'smooth_mip_sampling',
    'icon_resource',
    'restrict_language_choices_to_title',
)


def run_cmd(args: list[str], cwd: Path | None = None, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        text=True,
        encoding='utf-8',
        errors='replace',
        capture_output=True,
        check=check,
    )


def git_rev_parse(repo: Path, ref: str) -> str | None:
    res = run_cmd(['git', '-C', str(repo), 'rev-parse', '--verify', ref])
    if res.returncode != 0:
        return None
    return res.stdout.strip()


def git_log_range(repo: Path, old_sha: str, new_sha: str) -> list[tuple[str, str]]:
    """Return [(short_sha, subject), ...] for commits in old_sha..new_sha."""
    if not old_sha or not new_sha or old_sha == new_sha:
        return []
    res = run_cmd(['git', '-C', str(repo), 'log', '--no-merges', '--format=%h\t%s', f'{old_sha}..{new_sha}'])
    if res.returncode != 0:
        return []
    commits: list[tuple[str, str]] = []
    for line in res.stdout.splitlines():
        if '\t' in line:
            sha, subject = line.split('\t', 1)
            commits.append((sha.strip(), subject.strip()))
    return commits


def compare_pin(
    repo: Path, pin: str | None, head: str | None, project_id: str, short_len: int
) -> dict[str, object]:
    """Compare a project's pinned submodule SHA against the shared upstream HEAD."""
    if not pin:
        return {'status': 'missing', 'cell': 'unknown', 'missing_shared': [], 'ahead': 0, 'behind': 0}
    short = pin[:short_len]
    if not head:
        return {'status': 'no_head', 'cell': f'{short} (upstream ref unknown)', 'missing_shared': [], 'ahead': 0, 'behind': 0}
    if pin == head:
        return {'status': 'current', 'cell': f'{short} (up to date)', 'missing_shared': [], 'ahead': 0, 'behind': 0}
    if not git_rev_parse(repo, f'{pin}^{{commit}}'):
        return {
            'status': 'unfetched',
            'cell': f'{short} (not in local history / different branch)',
            'missing_shared': [],
            'ahead': 0,
            'behind': 0,
        }
    behind_all = git_log_range(repo, pin, head)
    ahead_all = git_log_range(repo, head, pin)
    behind_rel = [(s, m) for s, m in behind_all if is_relevant_to_project(m, project_id)]
    if ahead_all and not behind_all:
        return {
            'status': 'ahead',
            'cell': f'{short} ({len(ahead_all)} ahead)',
            'missing_shared': [],
            'ahead': len(ahead_all),
            'behind': 0,
        }
    if ahead_all and behind_all:
        return {
            'status': 'diverged',
            'cell': f'{short} (diverged: {len(ahead_all)} ahead, {len(behind_rel)} shared / {len(behind_all)} total behind)',
            'missing_shared': behind_rel,
            'ahead': len(ahead_all),
            'behind': len(behind_all),
        }
    return {
        'status': 'behind',
        'cell': f'{short} ({len(behind_rel)} shared / {len(behind_all)} total behind)',
        'missing_shared': behind_rel,
        'ahead': 0,
        'behind': len(behind_all),
    }


def classify_commit_owner(subject: str) -> str | None:
    """Return canonical game ID if the commit subject is scoped to one game, else None (shared)."""
    m = re.match(r'^([^:]{2,32}):\s', subject)
    if not m:
        return None
    prefix = m.group(1).strip().lower()
    return GAME_PREFIX_ALIASES.get(prefix)


def is_relevant_to_project(subject: str, project_id: str) -> bool:
    """True if commit is shared (no single-game prefix) or belongs to project_id."""
    canonical = GAME_PREFIX_ALIASES.get(project_id.lower(), project_id.lower())
    owner = classify_commit_owner(subject)
    return owner is None or owner == canonical


def resolve_upstream_ref(submod: Path, preferred: str | None, fallbacks: tuple[str, ...]) -> tuple[str, str | None]:
    candidates = ([preferred] if preferred else []) + list(fallbacks)
    for ref in candidates:
        sha = git_rev_parse(submod, ref)
        if sha:
            return ref, sha
    return (preferred or fallbacks[0]), None


def read_project_id(project_dir: Path) -> str:
    game_json = project_dir / 'game.json'
    if game_json.is_file():
        try:
            data = json.loads(game_json.read_text(encoding='utf-8'))
            gid = data.get('id')
            if isinstance(gid, str) and gid:
                # Normalize shinobido2 -> utakata if folder is named utakata
                if project_dir.name.lower() == 'utakata':
                    return 'utakata'
                return gid
        except (OSError, ValueError):
            pass
    return project_dir.name


def get_local_submodule_pin(project_dir: Path, submod_path: str) -> tuple[str | None, str | None]:
    """Return (gitlink_sha_at_HEAD, checked_out_HEAD_sha)."""
    gitlink = git_rev_parse(project_dir, f'HEAD:{submod_path}')
    sub_dir = project_dir / submod_path
    checked_out = git_rev_parse(sub_dir, 'HEAD') if sub_dir.is_dir() else None
    return gitlink, checked_out


def get_github_submodule_pin(org: str, repo: str, submod_path: str) -> str | None:
    res = run_cmd(['gh', 'api', f'repos/{org}/{repo}/contents/{submod_path}', '--jq', '.sha'])
    if res.returncode != 0:
        return None
    sha = res.stdout.strip()
    return sha if re.fullmatch(r'[0-9a-f]{40}', sha) else None


def parse_profile_defaults(profile_h: Path) -> dict[str, bool]:
    defaults: dict[str, bool] = {}
    if not profile_h.is_file():
        return defaults
    text = profile_h.read_text(encoding='utf-8', errors='replace')
    for field in PROFILE_BOOL_FIELDS:
        m = re.search(rf'\bbool\s+{re.escape(field)}\s*=\s*(true|false)\s*;', text)
        if m:
            defaults[field] = (m.group(1) == 'true')
    return defaults


def parse_game_profiles(vita3k_dir: Path) -> tuple[dict[str, bool], dict[str, dict[str, str]]]:
    """Parse Profile bool defaults and per-game overrides from vita3k/games/*/main.cpp."""
    profile_h = vita3k_dir / 'vita3k' / 'game-frontend' / 'profile.h'
    defaults = parse_profile_defaults(profile_h)
    games_dir = vita3k_dir / 'vita3k' / 'games'
    matrix: dict[str, dict[str, str]] = {}
    if not games_dir.is_dir():
        return defaults, matrix
    for entry in sorted(games_dir.iterdir()):
        main_cpp = entry / 'main.cpp'
        if not entry.is_dir() or not main_cpp.is_file():
            continue
        src = main_cpp.read_text(encoding='utf-8', errors='replace')
        row: dict[str, str] = {}
        for field in PROFILE_BOOL_FIELDS:
            m = re.search(rf'\.\s*{re.escape(field)}\s*=\s*(true|false)\b', src)
            if m:
                val = (m.group(1) == 'true')
                row[field] = 'on (explicit)' if val else 'OFF (explicit)'
            else:
                default_val = defaults.get(field, False)
                row[field] = 'on (default)' if default_val else 'off (default)'
        row['menu_i18n'] = 'yes' if '.menu_translations' in src else 'no'
        row['screen_latch'] = 'yes' if '.screen_latch' in src else 'no'
        matrix[entry.name] = row
    return defaults, matrix


def discover_local_siblings(project_dir: Path, explicit: list[str] | None, parent: str | None) -> list[Path]:
    if explicit:
        return [Path(p).resolve() for p in explicit]
    found: list[Path] = []
    resolved = project_dir.resolve()
    search_parent = Path(parent).resolve() if parent else resolved.parent
    try:
        for child in sorted(search_parent.iterdir()):
            if child.is_dir() and (child / 'game.json').is_file() and (child / '.git').exists():
                found.append(child)
    except OSError:
        pass
    if resolved not in found and (resolved / 'game.json').is_file():
        found.insert(0, resolved)
    return found


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    sep = '  '
    lines = [
        sep.join(h.ljust(widths[i]) for i, h in enumerate(headers)),
        sep.join('-' * widths[i] for i in range(len(headers))),
    ]
    for row in rows:
        lines.append(sep.join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return '\n'.join(lines)


def cmd_status(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    vita3k_dir = project_dir / 'third_party' / 'vita3k'
    recomp_dir = project_dir / 'third_party' / 'recomp'

    if args.fetch:
        for sub in (vita3k_dir, recomp_dir):
            if sub.is_dir():
                run_cmd(['git', '-C', str(sub), 'fetch', '--all', '--quiet'])

    v_ref, v_head = resolve_upstream_ref(vita3k_dir, args.vita3k_ref, ('origin/games', 'games', 'HEAD'))
    r_ref, r_head = resolve_upstream_ref(recomp_dir, args.recomp_ref, ('origin/main', 'main', 'HEAD'))

    projects: list[dict[str, object]] = []
    if args.github:
        for repo in args.repos:
            v_pin = get_github_submodule_pin(args.org, repo, 'third_party/vita3k')
            r_pin = get_github_submodule_pin(args.org, repo, 'third_party/recomp')
            projects.append({'id': repo, 'source': f'{args.org}/{repo}', 'vita3k': v_pin, 'recomp': r_pin})
    else:
        for sib in discover_local_siblings(project_dir, args.siblings, args.parent):
            pid = read_project_id(sib)
            v_gitlink, v_co = get_local_submodule_pin(sib, 'third_party/vita3k')
            r_gitlink, r_co = get_local_submodule_pin(sib, 'third_party/recomp')
            projects.append({
                'id': pid,
                'source': str(sib),
                'vita3k': v_gitlink or v_co,
                'vita3k_checked_out': v_co,
                'recomp': r_gitlink or r_co,
                'recomp_checked_out': r_co,
            })

    report_items = []
    table_rows = []
    for p in projects:
        pid = str(p['id'])
        v_pin = p['vita3k']
        r_pin = p['recomp']

        v_cmp = compare_pin(vita3k_dir, str(v_pin) if v_pin else None, v_head, pid, 9)
        r_cmp = compare_pin(recomp_dir, str(r_pin) if r_pin else None, r_head, pid, 7)

        table_rows.append([pid, str(v_cmp['cell']), str(r_cmp['cell'])])
        report_items.append({
            'project': pid,
            'vita3k_pin': v_pin,
            'vita3k_status': v_cmp['status'],
            'vita3k_missing_shared': v_cmp['missing_shared'],
            'recomp_pin': r_pin,
            'recomp_status': r_cmp['status'],
            'recomp_missing_shared': r_cmp['missing_shared'],
        })

    defaults, profile_matrix = parse_game_profiles(vita3k_dir)

    if args.json:
        print(json.dumps({
            'vita3k_ref': v_ref,
            'vita3k_head': v_head,
            'recomp_ref': r_ref,
            'recomp_head': r_head,
            'projects': report_items,
            'profile_defaults': defaults,
            'profile_matrix': profile_matrix,
        }, indent=2))
        return 0

    print(f'Shared refs: vita3k={v_ref} ({(v_head or "?")[:9]}), recomp={r_ref} ({(r_head or "?")[:7]})\n')
    print(format_table(['Project', 'third_party/vita3k', 'third_party/recomp'], table_rows))

    for item in report_items:
        v_miss = item['vita3k_missing_shared']
        r_miss = item['recomp_missing_shared']
        if not v_miss and not r_miss:
            continue
        print(f'\n--- {item["project"]}: missing shared commits ---')
        for sha, subj in v_miss:
            print(f'  [vita3k] {sha} {subj}')
        for sha, subj in r_miss:
            print(f'  [recomp] {sha} {subj}')

    if profile_matrix:
        print('\n--- game-frontend Profile capability matrix ---')
        cols = ['game'] + list(PROFILE_BOOL_FIELDS) + ['menu_i18n', 'screen_latch']
        m_rows = [[g] + [profile_matrix[g].get(c, '?') for c in cols[1:]] for g in sorted(profile_matrix)]
        print(format_table(cols, m_rows))

    return 0


def cmd_pre_release(args: argparse.Namespace) -> int:
    project_dir = Path(args.project).resolve()
    pid = read_project_id(project_dir)
    vita3k_dir = project_dir / 'third_party' / 'vita3k'
    recomp_dir = project_dir / 'third_party' / 'recomp'

    if args.fetch:
        for sub in (vita3k_dir, recomp_dir):
            if sub.is_dir():
                run_cmd(['git', '-C', str(sub), 'fetch', '--all', '--quiet'])

    since_tag = args.since_tag
    if not since_tag:
        res = run_cmd(['git', '-C', str(project_dir), 'describe', '--tags', '--abbrev=0', '--match', 'v*'])
        since_tag = res.stdout.strip() if res.returncode == 0 else None

    v_ref, v_upstream = resolve_upstream_ref(vita3k_dir, args.vita3k_ref, ('origin/games', 'games', 'HEAD'))
    r_ref, r_upstream = resolve_upstream_ref(recomp_dir, args.recomp_ref, ('origin/main', 'main', 'HEAD'))

    v_cur_gitlink, v_cur_co = get_local_submodule_pin(project_dir, 'third_party/vita3k')
    r_cur_gitlink, r_cur_co = get_local_submodule_pin(project_dir, 'third_party/recomp')
    v_cur = v_cur_co or v_cur_gitlink
    r_cur = r_cur_co or r_cur_gitlink

    v_old = git_rev_parse(project_dir, f'{since_tag}:third_party/vita3k') if since_tag else None
    r_old = git_rev_parse(project_dir, f'{since_tag}:third_party/recomp') if since_tag else None

    v_behind = [c for c in (git_log_range(vita3k_dir, v_cur, v_upstream) if (v_cur and v_upstream) else [])
                if is_relevant_to_project(c[1], pid)]
    r_behind = [c for c in (git_log_range(recomp_dir, r_cur, r_upstream) if (r_cur and r_upstream) else [])
                if is_relevant_to_project(c[1], pid)]

    v_since = [c for c in (git_log_range(vita3k_dir, v_old, v_cur) if (v_old and v_cur) else [])
               if is_relevant_to_project(c[1], pid)]
    r_since = [c for c in (git_log_range(recomp_dir, r_old, r_cur) if (r_old and r_cur) else [])
               if is_relevant_to_project(c[1], pid)]

    if args.markdown:
        print(f'### Shared changes in `{pid}` since `{since_tag or "initial"}`')
        if v_since:
            print('\n**Frontend & Emulator (`third_party/vita3k`)**')
            for sha, subj in v_since:
                print(f'- {subj} (`{sha}`)')
        if r_since:
            print('\n**Setup & Recompiler (`third_party/recomp`)**')
            for sha, subj in r_since:
                print(f'- {subj} (`{sha}`)')
        if not v_since and not r_since:
            print('\n- No shared submodule changes since the previous tag.')
    else:
        print(f'Pre-release audit for {pid} (since tag: {since_tag or "none"})')
        print(f'  third_party/vita3k: pinned={(v_cur_gitlink or "?")[:9]} checked_out={(v_cur_co or "?")[:9]} upstream({v_ref})={(v_upstream or "?")[:9]}')
        print(f'  third_party/recomp: pinned={(r_cur_gitlink or "?")[:7]} checked_out={(r_cur_co or "?")[:7]} upstream({r_ref})={(r_upstream or "?")[:7]}')

        if v_cur_gitlink and v_cur_co and v_cur_gitlink != v_cur_co:
            print('  WARNING: third_party/vita3k checked-out HEAD differs from committed gitlink!')
        if r_cur_gitlink and r_cur_co and r_cur_gitlink != r_cur_co:
            print('  WARNING: third_party/recomp checked-out HEAD differs from committed gitlink!')

        if v_behind or r_behind:
            print('\nWARNING: Submodules are behind upstream on shared/relevant commits:')
            for sha, subj in v_behind:
                print(f'  [vita3k behind] {sha} {subj}')
            for sha, subj in r_behind:
                print(f'  [recomp behind] {sha} {subj}')
        else:
            print('\nSubmodules are up to date with upstream shared commits.')

        print(f'\nShared & {pid} changes since {since_tag or "none"}:')
        for sha, subj in v_since:
            print(f'  [vita3k] {sha} {subj}')
        for sha, subj in r_since:
            print(f'  [recomp] {sha} {subj}')
        if not v_since and not r_since:
            print('  (none)')

        _, matrix = parse_game_profiles(vita3k_dir)
        game_dir_name = PROJECT_TO_GAME_DIR.get(pid.lower(), pid.lower())
        if game_dir_name in matrix:
            row = matrix[game_dir_name]
            print(f'\nProfile flags for {game_dir_name}:')
            for k, v in row.items():
                print(f'  {k}: {v}')

    if args.fail_if_behind and (v_behind or r_behind):
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Audit shared submodules and Profile parity across sibling projects.')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_status = sub.add_parser('status', help='Compare pinned submodules and Profile flags across sibling projects.')
    p_status.add_argument('--project', default='.', help='Current project directory (default: .)')
    p_status.add_argument('--siblings', nargs='+', help='Explicit local sibling project directories')
    p_status.add_argument('--parent', help='Parent directory to scan for sibling checkouts')
    p_status.add_argument('--github', action='store_true', help='Query sibling pins from GitHub via `gh api`')
    p_status.add_argument('--org', default=DEFAULT_ORG, help=f'GitHub org/owner (default: {DEFAULT_ORG})')
    p_status.add_argument('--repos', nargs='+', default=list(DEFAULT_REPOS), help='GitHub repo names to audit')
    p_status.add_argument('--vita3k-ref', help='Reference in third_party/vita3k to compare against')
    p_status.add_argument('--recomp-ref', help='Reference in third_party/recomp to compare against')
    p_status.add_argument('--fetch', action='store_true', help='Run git fetch in shared submodules first')
    p_status.add_argument('--json', action='store_true', help='Emit JSON instead of tables')
    p_status.set_defaults(func=cmd_status)

    p_pre = sub.add_parser('pre-release', help='Check submodule freshness and summarize shared changes since last tag.')
    p_pre.add_argument('--project', default='.', help='Project directory (default: .)')
    p_pre.add_argument('--since-tag', help='Compare against this tag (default: latest v* tag)')
    p_pre.add_argument('--vita3k-ref', help='Upstream ref in third_party/vita3k')
    p_pre.add_argument('--recomp-ref', help='Upstream ref in third_party/recomp')
    p_pre.add_argument('--fetch', action='store_true', help='Run git fetch in shared submodules first')
    p_pre.add_argument('--fail-if-behind', action='store_true', help='Exit 2 if submodules are behind upstream')
    p_pre.add_argument('--markdown', action='store_true', help='Output Markdown bullets for CHANGELOG/release notes')
    p_pre.set_defaults(func=cmd_pre_release)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == '__main__':
    sys.exit(main())
