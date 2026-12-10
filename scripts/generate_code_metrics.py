#!/usr/bin/env python3
"""Generate a GitHub profile code activity SVG.

The script intentionally uses only the Python standard library so it can be
copied into a profile README repository and run from GitHub Actions without
installing dependencies.
"""


import argparse
import calendar
import io
import json
import math
import os
import sys
import urllib.parse
import urllib.request
import zipfile
import concurrent.futures
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Iterable
from xml.sax.saxutils import escape


GITHUB_API = "https://api.github.com"
CARD_WIDTH = 920
CARD_HEIGHT = 556
MAX_FILE_SIZE = 1048576  # 1MB
MAX_ARCHIVE_WORKERS = 4

SKIP_DIRS = {
    ".git",
    ".github",
    ".idea",
    ".next",
    ".terraform",
    ".venv",
    ".vscode",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "htmlcov",
    "node_modules",
    "out",
    "target",
    "vendor",
}

LANG_BY_SUFFIX = {
    ".astro": "Astro",
    ".bash": "Shell",
    ".c": "C/C++",
    ".cc": "C/C++",
    ".cpp": "C/C++",
    ".cs": "C#",
    ".css": "CSS",
    ".dockerfile": "Dockerfile",
    ".go": "Go",
    ".h": "C/C++",
    ".hpp": "C/C++",
    ".html": "HTML",
    ".htm": "HTML",
    ".ipynb": "Jupyter Notebook",
    ".java": "Java",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".mdx": "MDX",
    ".php": "PHP",
    ".ps1": "PowerShell",
    ".py": "Python",
    ".r": "R",
    ".rs": "Rust",
    ".sass": "Sass",
    ".scss": "SCSS",
    ".sh": "Shell",
    ".sql": "SQL",
    ".tf": "HCL",
    ".tfvars": "HCL",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".vue": "Vue",
}

LINE_COMMENT = {
    "Astro": ("//",),
    "C/C++": ("//",),
    "C#": ("//",),
    "Dockerfile": ("#",),
    "Go": ("//",),
    "HCL": ("#", "//"),
    "Java": ("//",),
    "JavaScript": ("//",),
    "Jupyter Notebook": ("#",),
    "PHP": ("//", "#"),
    "PowerShell": ("#",),
    "Python": ("#",),
    "R": ("#",),
    "Rust": ("//",),
    "Sass": ("//",),
    "SCSS": ("//",),
    "Shell": ("#",),
    "SQL": ("--",),
    "TypeScript": ("//",),
    "Vue": ("//",),
}

BLOCK_COMMENT = {
    "Astro": [("/*", "*/"), ("<!--", "-->")],
    "C/C++": [("/*", "*/")],
    "C#": [("/*", "*/")],
    "CSS": [("/*", "*/")],
    "Go": [("/*", "*/")],
    "HTML": [("<!--", "-->")],
    "Java": [("/*", "*/")],
    "JavaScript": [("/*", "*/")],
    "PHP": [("/*", "*/")],
    "Rust": [("/*", "*/")],
    "SCSS": [("/*", "*/")],
    "TypeScript": [("/*", "*/")],
    "Vue": [("/*", "*/"), ("<!--", "-->")],
}

# Categorical slots for the language mix, in fixed order. The light and dark
# values are the same hues stepped for each surface, so the card stays legible
# in both GitHub themes.
SERIES_LIGHT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac"]
SERIES_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b"]

THEME_LIGHT = {
    "surface": "#ffffff",
    "tile": "#f6f8fa",
    "border": "#d8dee4",
    "grid": "#e6e9ed",
    "text": "#191919",
    "text2": "#666666",
    "other": "#9aa1a9",
}
THEME_DARK = {
    "surface": "#191919",
    "tile": "#212121",
    "border": "#333333",
    "grid": "#2e2e2e",
    "text": "#efefef",
    "text2": "#9c9c9c",
    "other": "#6b6b6b",
}

CARD_PADDING = 32
PLOT_TOP = 262
PLOT_BASE = 386
CHART_WIDTH = 408
CHART_AXIS_WIDTH = 44


@dataclass(frozen=True)
class Repository:
    name: str
    private: bool
    default_branch: str


@dataclass(frozen=True)
class CommitStat:
    repo: str
    private: bool
    sha: str
    date: datetime
    additions: int
    deletions: int
    files: int


@dataclass(frozen=True)
class MonthMetric:
    label: str
    month: str
    days: int
    commits: int
    additions: int
    deletions: int

    @property
    def changed(self) -> int:
        return self.additions + self.deletions

    @property
    def commits_per_day(self) -> float:
        return round(self.commits / self.days, 2) if self.days else 0.0

    @property
    def lines_per_day(self) -> int:
        return round(self.changed / self.days) if self.days else 0


@dataclass(frozen=True)
class LanguageMetric:
    name: str
    loc: int
    percent: float
    files: int


@dataclass(frozen=True)
class LocMetrics:
    repos_scanned: int
    total_loc: int
    languages: list[LanguageMetric]


@dataclass(frozen=True)
class CardConfig:
    owner: str
    today: date
    months: int


@dataclass(frozen=True)
class MetricsCard:
    owner: str
    period_label: str
    updated_label: str
    repo_count: int
    public_repos: int
    private_repos: int
    total_commits: int
    active_days: int
    avg_commits_per_day: float
    avg_lines_per_day: int
    total_additions: int
    total_deletions: int
    total_changed: int
    source_loc: int
    monthly: list[MonthMetric]
    languages: list[LanguageMetric]


def _get_origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else 0)
    return (scheme, host, port)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            if _get_origin(req.full_url) != _get_origin(newurl):
                if new_req.has_header("Authorization"):
                    new_req.remove_header("Authorization")
        return new_req


class GitHubClient:
    def __init__(self, token: str, api_url: str = GITHUB_API) -> None:
        if not token:
            raise ValueError("A GitHub token is required. Set METRICS_TOKEN or GITHUB_TOKEN.")
        self.api_url = api_url.rstrip("/")
        self.headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "code-metrics-svg-generator",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        self.opener = urllib.request.build_opener(SafeRedirectHandler())

    def request_json(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode("utf-8")
        url = self._url(path)
        self._require_api_origin(url, context="initial URL")
        req = urllib.request.Request(
            url,
            data=data,
            headers=self.headers,
            method=method,
        )
        with self.opener.open(req, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))

    def request_bytes(self, path: str) -> bytes:
        url = self._url(path)
        self._require_api_origin(url, context="initial URL")
        req = urllib.request.Request(url, headers=self.headers)
        with self.opener.open(req, timeout=120) as response:
            return response.read()

    def paginated_json(self, path: str) -> Iterable[Any]:
        url = self._url(path)
        while url:
            self._require_api_origin(url, context="pagination URL")
            req = urllib.request.Request(url, headers=self.headers)
            with self.opener.open(req, timeout=60) as response:
                items = json.loads(response.read().decode("utf-8"))
                yield from items
                next_url = parse_next_link(response.headers.get("Link", ""))
                if not next_url:
                    break
                url = urllib.parse.urljoin(response.geturl(), next_url)

    def _url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        return f"{self.api_url}/{path.lstrip('/')}"

    def _require_api_origin(self, url: str, *, context: str) -> None:
        if _get_origin(url) != _get_origin(self.api_url):
            raise ValueError(f"Cross-origin {context} rejected")


def parse_next_link(link_header: str) -> str | None:
    for part in link_header.split(","):
        section = part.strip()
        if 'rel="next"' not in section:
            continue
        start = section.find("<")
        end = section.find(">")
        if start != -1 and end != -1 and end > start:
            return section[start + 1 : end]
    return None


def first_day_months_ago(today: date, months: int) -> date:
    month_index = today.year * 12 + today.month - (months - 1)
    year = (month_index - 1) // 12
    month = ((month_index - 1) % 12) + 1
    return date(year, month, 1)


def month_starts(start: date, end: date) -> list[date]:
    months = []
    current = date(start.year, start.month, 1)
    while current <= end:
        months.append(current)
        if current.month == 12:
            current = date(current.year + 1, 1, 1)
        else:
            current = date(current.year, current.month + 1, 1)
    return months


def add_month(value: date) -> date:
    if value.month == 12:
        return date(value.year + 1, 1, 1)
    return date(value.year, value.month + 1, 1)


def days_in_period_month(month_start: date, start: date, end: date) -> int:
    next_month = add_month(month_start)
    month_end = next_month - timedelta(days=1)
    window_start = max(month_start, start)
    window_end = min(month_end, end)
    if window_end < window_start:
        return 0
    return (window_end - window_start).days + 1


def build_monthly_series(commits: list[CommitStat], start: date, end: date) -> list[MonthMetric]:
    commits_by_month: dict[tuple[int, int], list[CommitStat]] = {}
    for commit in commits:
        d = commit.date.date()
        key = (d.year, d.month)
        if key not in commits_by_month:
            commits_by_month[key] = []
        commits_by_month[key].append(commit)

    metrics = []
    for month_start in month_starts(start, end):
        key = (month_start.year, month_start.month)
        month_commits = commits_by_month.get(key, [])
        metrics.append(
            MonthMetric(
                label=month_start.strftime("%b"),
                month=month_start.strftime("%Y-%m"),
                days=days_in_period_month(month_start, start, end),
                commits=len(month_commits),
                additions=sum(commit.additions for commit in month_commits),
                deletions=sum(commit.deletions for commit in month_commits),
            )
        )
    return metrics


def format_compact(value: float | int) -> str:
    numeric = float(value)
    sign = "-" if numeric < 0 else ""
    numeric = abs(numeric)
    if numeric >= 1_000_000:
        return f"{sign}{numeric / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    if numeric >= 1_000:
        return f"{sign}{numeric / 1_000:.1f}".rstrip("0").rstrip(".") + "k"
    if numeric.is_integer():
        return f"{sign}{int(numeric)}"
    return f"{sign}{numeric:.1f}".rstrip("0").rstrip(".")


def fetch_repositories(client: GitHubClient, owner: str) -> list[Repository]:
    query = """
    query($login:String!, $cursor:String) {
      user(login:$login) {
        repositories(first:100, after:$cursor, ownerAffiliations:OWNER, orderBy:{field:UPDATED_AT, direction:DESC}) {
          pageInfo { hasNextPage endCursor }
          nodes {
            name
            isFork
            isPrivate
            defaultBranchRef { name }
          }
        }
      }
    }
    """
    repositories: list[Repository] = []
    cursor = None
    while True:
        payload = {"query": query, "variables": {"login": owner, "cursor": cursor}}
        result = client.request_json("POST", "/graphql", payload)
        page = result["data"]["user"]["repositories"]
        for node in page["nodes"]:
            branch = node.get("defaultBranchRef")
            if node["isFork"] or not branch:
                continue
            repositories.append(
                Repository(
                    name=node["name"],
                    private=bool(node["isPrivate"]),
                    default_branch=branch["name"],
                )
            )
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]
    return repositories


def fetch_commit_stats(
    client: GitHubClient,
    owner: str,
    repositories: list[Repository],
    since: datetime,
) -> list[CommitStat]:
    stats: list[CommitStat] = []
    since_text = since.replace(microsecond=0).isoformat().replace("+00:00", "Z")

    user_query = "query($login:String!) { user(login:$login) { id } }"
    user_result = client.request_json("POST", "/graphql", {"query": user_query, "variables": {"login": owner}})
    user_data = user_result.get("data", {}).get("user")
    if not user_data:
        return []
    author_id = user_data["id"]

    query = """
    query($owner:String!, $repo:String!, $since:GitTimestamp!, $authorId:ID!, $cursor:String) {
      repository(owner:$owner, name:$repo) {
        defaultBranchRef {
          target {
            ... on Commit {
              history(since:$since, author:{id:$authorId}, first:100, after:$cursor) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  oid
                  authoredDate
                  additions
                  deletions
                  changedFilesIfAvailable
                }
              }
            }
          }
        }
      }
    }
    """

    for repo in repositories:
        cursor = None
        while True:
            payload = {
                "query": query,
                "variables": {
                    "owner": owner,
                    "repo": repo.name,
                    "since": since_text,
                    "authorId": author_id,
                    "cursor": cursor
                }
            }
            result = client.request_json("POST", "/graphql", payload)
            repo_node = result.get("data", {}).get("repository")
            if not repo_node or not repo_node.get("defaultBranchRef"):
                break

            history = repo_node["defaultBranchRef"]["target"].get("history")
            if not history:
                break

            for node in history.get("nodes") or []:
                commit_date = datetime.fromisoformat(node["authoredDate"].replace("Z", "+00:00"))
                stats.append(
                    CommitStat(
                        repo=repo.name,
                        private=repo.private,
                        sha=node["oid"],
                        date=commit_date,
                        additions=node.get("additions") or 0,
                        deletions=node.get("deletions") or 0,
                        files=node.get("changedFilesIfAvailable") or 0,
                    )
                )

            if not history.get("pageInfo", {}).get("hasNextPage"):
                break
            cursor = history["pageInfo"]["endCursor"]

    return stats


def language_for(path: PurePosixPath | Path) -> str | None:
    name = path.name.lower()
    if name == "dockerfile":
        return "Dockerfile"
    return LANG_BY_SUFFIX.get(path.suffix.lower())


def strip_block_comments(line: str, state: dict[str, str | None], lang: str) -> str:
    pairs = BLOCK_COMMENT.get(lang, [])
    if not pairs:
        return line
    text = line
    output = ""
    while text:
        if state.get("end"):
            end = text.find(state["end"] or "")
            if end == -1:
                return output
            text = text[end + len(state["end"] or "") :]
            state["end"] = None
            continue
        starts = [(text.find(start), start, end) for start, end in pairs if text.find(start) != -1]
        if not starts:
            output += text
            break
        pos, start_token, end_token = min(starts, key=lambda item: item[0])
        output += text[:pos]
        rest = text[pos + len(start_token) :]
        end_pos = rest.find(end_token)
        if end_pos == -1:
            state["end"] = end_token
            break
        text = rest[end_pos + len(end_token) :]
    return output


def is_code_line(line: str, state: dict[str, str | None], lang: str) -> bool:
    stripped = strip_block_comments(line, state, lang).strip()
    if not stripped:
        return False
    return not stripped.startswith(LINE_COMMENT.get(lang, ()))


def count_text_lines(text: str, lang: str) -> int:
    state: dict[str, str | None] = {"end": None}
    return sum(1 for line in text.splitlines() if is_code_line(line, state, lang))


def count_notebook_source(source: Any) -> int:
    if isinstance(source, str):
        lines = source.splitlines()
    else:
        lines = [str(line).rstrip("\n") for line in source or []]
    state: dict[str, str | None] = {"end": None}
    return sum(1 for line in lines if is_code_line(line, state, "Jupyter Notebook"))


def count_notebook_lines(path: Path) -> int:
    data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    return count_notebook_data(data)


def count_notebook_data(data: dict[str, Any]) -> int:
    count = 0
    for cell in data.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        count += count_notebook_source(cell.get("source", []))
    return count


def should_skip(path: PurePosixPath | Path) -> bool:
    return not SKIP_DIRS.isdisjoint(path.parts)


def count_source_loc(paths: Iterable[Path]) -> LocMetrics:
    totals: dict[str, int] = {}
    files: dict[str, int] = {}
    repos_scanned = 0
    for root in paths:
        if not root.exists():
            continue
        repos_scanned += 1
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]

            p_dir = Path(dirpath)
            if should_skip(p_dir):
                dirnames[:] = []
                continue

            for filename in filenames:
                path = p_dir / filename
                if not path.is_file() or should_skip(path):
                    continue
                lang = language_for(path)
                if not lang:
                    continue
                if lang == "Jupyter Notebook":
                    loc = count_notebook_lines(path)
                else:
                    loc = count_text_lines(path.read_text(encoding="utf-8", errors="ignore"), lang)
                if loc <= 0:
                    continue
                totals[lang] = totals.get(lang, 0) + loc
                files[lang] = files.get(lang, 0) + 1
    return loc_metrics_from_totals(totals, files, repos_scanned)


def _process_zip_member(zip_file: zipfile.ZipFile, member: zipfile.ZipInfo) -> tuple[str, int] | None:
    if member.is_dir():
        return None
    path = PurePosixPath(member.filename)
    if path.is_absolute() or ".." in path.parts:
        return None
    relative_parts = path.parts[1:] if len(path.parts) > 1 else path.parts
    relative = PurePosixPath(*relative_parts)
    if should_skip(relative):
        return None
    lang = language_for(relative)
    if not lang:
        return None

    if member.file_size > MAX_FILE_SIZE:
        return None

    try:
        with zip_file.open(member) as f:
            raw = f.read(MAX_FILE_SIZE + 1)
            if len(raw) > MAX_FILE_SIZE:
                return None
    except zipfile.BadZipFile:
        return None

    if lang == "Jupyter Notebook":
        try:
            data = json.loads(raw.decode("utf-8", errors="ignore"))
        except json.JSONDecodeError:
            return None
        loc = count_notebook_data(data)
    else:
        loc = count_text_lines(raw.decode("utf-8", errors="ignore"), lang)
    if loc <= 0:
        return None

    return lang, loc


def count_source_loc_from_archives(
    client: GitHubClient,
    owner: str,
    repositories: list[Repository],
) -> LocMetrics:
    totals: dict[str, int] = {}
    files: dict[str, int] = {}
    repos_scanned = 0

    def _process_repo(repo: Repository) -> tuple[dict[str, int], dict[str, int]]:
        archive = client.request_bytes(f"/repos/{owner}/{repo.name}/zipball/{repo.default_branch}")
        repo_totals: dict[str, int] = {}
        repo_files: dict[str, int] = {}
        with zipfile.ZipFile(io.BytesIO(archive)) as zip_file:
            for member in zip_file.infolist():
                result = _process_zip_member(zip_file, member)
                if result:
                    lang, loc = result
                    repo_totals[lang] = repo_totals.get(lang, 0) + loc
                    repo_files[lang] = repo_files.get(lang, 0) + 1
        return repo_totals, repo_files

    if not repositories:
        return loc_metrics_from_totals(totals, files, repos_scanned)

    max_workers = min(MAX_ARCHIVE_WORKERS, len(repositories))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        for repo_totals, repo_files in executor.map(_process_repo, repositories):
            repos_scanned += 1
            for lang, loc in repo_totals.items():
                totals[lang] = totals.get(lang, 0) + loc
            for lang, count in repo_files.items():
                files[lang] = files.get(lang, 0) + count

    return loc_metrics_from_totals(totals, files, repos_scanned)


def loc_metrics_from_totals(totals: dict[str, int], files: dict[str, int], repos_scanned: int) -> LocMetrics:
    total_loc = sum(totals.values())
    languages = [
        LanguageMetric(
            name=name,
            loc=loc,
            percent=round((loc / total_loc) * 100, 1) if total_loc else 0.0,
            files=files.get(name, 0),
        )
        for name, loc in sorted(totals.items(), key=lambda item: (-item[1], item[0].casefold(), item[0]))
    ]
    return LocMetrics(repos_scanned=repos_scanned, total_loc=total_loc, languages=languages)


def grouped_languages(loc: LocMetrics, count: int = 5) -> list[LanguageMetric]:
    top = loc.languages[:count]
    other_loc = loc.total_loc - sum(lang.loc for lang in top)
    other_files = sum(lang.files for lang in loc.languages[count:])
    result = list(top)
    if other_loc > 0:
        result.append(
            LanguageMetric(
                name="Other",
                loc=other_loc,
                percent=round((other_loc / loc.total_loc) * 100, 1) if loc.total_loc else 0.0,
                files=other_files,
            )
        )
    return result


def build_card(
    config: CardConfig,
    repositories: list[Repository],
    commit_stats: list[CommitStat],
    loc_metrics: LocMetrics,
) -> MetricsCard:
    start = first_day_months_ago(config.today, config.months)
    monthly = build_monthly_series(commit_stats, start=start, end=config.today)
    total_days = (config.today - start).days + 1
    total_additions = sum(commit.additions for commit in commit_stats)
    total_deletions = sum(commit.deletions for commit in commit_stats)
    total_changed = total_additions + total_deletions
    active_days = len({commit.date.date() for commit in commit_stats})
    return MetricsCard(
        owner=config.owner,
        period_label=f"{start.strftime('%b %Y')}-{config.today.strftime('%b %Y')}",
        updated_label=config.today.strftime("%b %-d, %Y") if os.name != "nt" else config.today.strftime("%b %#d, %Y"),
        repo_count=len(repositories),
        public_repos=sum(1 for repo in repositories if not repo.private),
        private_repos=sum(1 for repo in repositories if repo.private),
        total_commits=len(commit_stats),
        active_days=active_days,
        avg_commits_per_day=round(len(commit_stats) / total_days, 2) if total_days else 0.0,
        avg_lines_per_day=round(total_changed / total_days) if total_days else 0,
        total_additions=total_additions,
        total_deletions=total_deletions,
        total_changed=total_changed,
        source_loc=loc_metrics.total_loc,
        monthly=monthly,
        languages=grouped_languages(loc_metrics),
    )


def nice_ceiling(value: float) -> float:
    """Round a chart maximum up to a clean axis value (1, 2, 2.5, 5 or 10 times a power of ten)."""
    if value <= 0:
        return 1.0
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 2.5, 5, 10):
        candidate = step * magnitude
        if candidate >= value:
            return float(candidate)
    return float(10 * magnitude)


def column_path(x: float, top: float, width: float, baseline: float, radius: float = 4.0) -> str:
    """A column with a rounded data end and a square baseline."""
    radius = min(radius, width / 2, max(0.0, baseline - top))
    left, right = round(x, 1), round(x + width, 1)
    top = round(top, 1)
    return (
        f"M {left} {baseline} L {left} {round(top + radius, 1)} "
        f"Q {left} {top} {round(left + radius, 1)} {top} "
        f"L {round(right - radius, 1)} {top} "
        f"Q {right} {top} {right} {round(top + radius, 1)} "
        f"L {right} {baseline} Z"
    )


def is_partial_month(month: MonthMetric) -> bool:
    try:
        year, month_number = (int(part) for part in month.month.split("-"))
    except ValueError:
        return False
    return month.days < calendar.monthrange(year, month_number)[1]


def theme_css(theme: dict[str, str], series: list[str]) -> str:
    tokens = [f"--{name}: {value};" for name, value in theme.items()]
    tokens += [f"--s{index}: {color};" for index, color in enumerate(series, start=1)]
    return " ".join(tokens)


def render_svg_defs() -> str:
    font = "-apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
    series_rules = "\n      ".join(f".s{index} {{ fill: var(--s{index}); }}" for index in range(1, len(SERIES_LIGHT) + 1))
    bar_width = CARD_WIDTH - 2 * CARD_PADDING
    return f"""<defs>
    <clipPath id="langClip"><rect x="{CARD_PADDING}" y="470" width="{bar_width}" height="12" rx="6"/></clipPath>
    <style>
      svg {{ {theme_css(THEME_LIGHT, SERIES_LIGHT)} }}
      @media (prefers-color-scheme: dark) {{
        svg {{ {theme_css(THEME_DARK, SERIES_DARK)} }}
      }}
      text {{ font-family: {font}; }}
      .surface {{ fill: var(--surface); stroke: var(--border); }}
      .tile {{ fill: var(--tile); }}
      .grid {{ stroke: var(--grid); stroke-width: 1; }}
      .title {{ font-size: 22px; font-weight: 600; fill: var(--text); }}
      .sub {{ font-size: 13px; fill: var(--text2); }}
      .label {{ font-size: 12px; fill: var(--text2); }}
      .stat {{ font-size: 26px; font-weight: 600; fill: var(--text); }}
      .detail {{ font-size: 11px; fill: var(--text2); }}
      .panelTitle {{ font-size: 14px; font-weight: 600; fill: var(--text); }}
      .axis {{ font-size: 10px; fill: var(--text2); }}
      .value {{ font-size: 11px; font-weight: 600; fill: var(--text); }}
      .legend {{ font-size: 12px; fill: var(--text); }}
      .legendPct {{ font-size: 12px; font-weight: 600; fill: var(--text); text-anchor: end; }}
      {series_rules}
      .other {{ fill: var(--other); }}
      .partial {{ opacity: 0.45; }}
    </style>
  </defs>"""


def stat_box(x: int, value: Any, label: str, width: int = 202, detail: str = "") -> str:
    detail_text = f'<text x="{x + 16}" y="176" class="detail">{escape(detail)}</text>' if detail else ""
    return f"""<g>
    <rect x="{x}" y="104" width="{width}" height="86" rx="8" class="tile"/>
    <text x="{x + 16}" y="128" class="label">{escape(label)}</text><text x="{x + 16}" y="158" class="stat">{escape(str(value))}</text>{detail_text}
  </g>"""


def render_svg_stats(card: MetricsCard) -> str:
    repo_word = "repository" if card.repo_count == 1 else "repositories"
    return f"""  {stat_box(32, format_compact(card.total_commits), "Commits", detail=f"{card.avg_commits_per_day:g} per day on average")}
  {stat_box(250, card.active_days, "Active days", detail="Days with at least one commit")}
  {stat_box(468, format_compact(card.total_changed), "Lines changed", detail=f"+{format_compact(card.total_additions)} added, -{format_compact(card.total_deletions)} deleted")}
  {stat_box(686, format_compact(card.source_loc), "Source lines of code", detail=f"Across {card.repo_count} {repo_word}")}"""


def chart_grid(start_x: float, end_x: float) -> str:
    mid = (PLOT_TOP + PLOT_BASE) // 2
    return "".join(
        f'<line x1="{start_x}" y1="{y}" x2="{end_x}" y2="{y}" class="grid"/>' for y in (PLOT_TOP, mid, PLOT_BASE)
    )


def render_column_chart(title: str, x: int, monthly: list[MonthMetric], values: list[float], series_class: str) -> str:
    """One measure per month as columns on a zero baseline, with the peak month labeled."""
    plot_x = x + CHART_AXIS_WIDTH
    plot_width = CHART_WIDTH - CHART_AXIS_WIDTH
    plot_height = PLOT_BASE - PLOT_TOP
    top_value = nice_ceiling(max(values, default=0))
    slot = plot_width / max(1, len(values))
    bar_width = min(24.0, max(4.0, slot - 8))
    peak_index = max(range(len(values)), key=lambda index: values[index]) if values and max(values) > 0 else None
    partial_last = bool(monthly) and is_partial_month(monthly[-1])

    mid = (PLOT_TOP + PLOT_BASE) // 2
    parts = [
        f'<text x="{x}" y="240" class="panelTitle">{escape(title)}</text>',
        chart_grid(plot_x, plot_x + plot_width),
        f'<text x="{plot_x - 8}" y="{PLOT_TOP + 4}" class="axis" text-anchor="end">{format_compact(top_value)}</text>',
        f'<text x="{plot_x - 8}" y="{mid + 4}" class="axis" text-anchor="end">{format_compact(top_value / 2)}</text>',
        f'<text x="{plot_x - 8}" y="{PLOT_BASE + 4}" class="axis" text-anchor="end">0</text>',
    ]
    if partial_last:
        parts.append(
            f'<text x="{x + CHART_WIDTH}" y="240" class="sub" text-anchor="end">'
            f"{escape(monthly[-1].label)} is month to date</text>"
        )
    for index, (month, value) in enumerate(zip(monthly, values)):
        center = plot_x + slot * (index + 0.5)
        if value > 0:
            height = max(2.0, value / top_value * plot_height)
            bar_top = PLOT_BASE - height
            css = series_class + (" partial" if partial_last and index == len(values) - 1 else "")
            parts.append(
                f'<path d="{column_path(center - bar_width / 2, bar_top, bar_width, PLOT_BASE)}" class="{css}"/>'
            )
            if index == peak_index:
                parts.append(
                    f'<text x="{round(center, 1)}" y="{round(bar_top - 6, 1)}" class="value" text-anchor="middle">'
                    f"{format_compact(value)}</text>"
                )
        parts.append(
            f'<text x="{round(center, 1)}" y="{PLOT_BASE + 18}" class="axis" text-anchor="middle">{escape(month.label)}</text>'
        )
    return "  <g>\n    " + "\n    ".join(parts) + "\n  </g>"


def render_language_mix(languages: list[LanguageMetric]) -> tuple[str, str]:
    bar_x = CARD_PADDING
    bar_y = 470
    bar_width = CARD_WIDTH - 2 * CARD_PADDING
    gap = 2
    available = bar_width - gap * max(0, len(languages) - 1)
    cursor = float(bar_x)
    segments = []
    legend = []
    column_width = bar_width / 3
    series_index = 0
    for index, language in enumerate(languages):
        if language.name == "Other" or series_index >= len(SERIES_LIGHT):
            css = "other"
        else:
            series_index += 1
            css = f"s{series_index}"
        if index == len(languages) - 1:
            width = (bar_x + bar_width) - cursor
        else:
            width = max(3.0, round(available * language.percent / 100, 1))
        segments.append(f'<rect x="{round(cursor, 1)}" y="{bar_y}" width="{round(width, 1)}" height="12" class="{css}"/>')
        cursor += width + gap
        x = round(bar_x + (index % 3) * column_width, 1)
        y = 510 + math.floor(index / 3) * 24
        legend.append(
            f'<rect x="{x}" y="{y - 10}" width="10" height="10" rx="2" class="{css}"/>'
            f'<text x="{x + 18}" y="{y}" class="legend">{escape(language.name)}</text>'
            f'<text x="{round(x + column_width - 85, 1)}" y="{y}" class="legendPct">{language.percent:g}%</text>'
        )
    return "\n    ".join(segments), "\n  ".join(legend)


def render_svg(card: MetricsCard) -> str:
    language_bar, language_legend = render_language_mix(card.languages)
    repo_word = "repository" if card.repo_count == 1 else "repositories"
    subtitle = (
        f"{card.period_label.replace('-', ' to ')} · {card.repo_count} {repo_word} "
        f"({card.public_repos} public, {card.private_repos} private)"
    )
    commits_chart = render_column_chart(
        "Commits per month", CARD_PADDING, card.monthly, [month.commits for month in card.monthly], "s1"
    )
    changed_chart = render_column_chart(
        "Lines changed per month",
        CARD_WIDTH - CARD_PADDING - CHART_WIDTH,
        card.monthly,
        [month.changed for month in card.monthly],
        "s2",
    )

    return f"""<svg width="{CARD_WIDTH}" height="{CARD_HEIGHT}" viewBox="0 0 {CARD_WIDTH} {CARD_HEIGHT}" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-labelledby="title desc">
  <title id="title">GitHub code activity for {escape(card.owner)}</title>
  <desc id="desc">{card.total_commits} authored commits, {format_compact(card.total_changed)} lines changed, {card.avg_commits_per_day} commits per day, {format_compact(card.avg_lines_per_day)} lines changed per day, and language percentages by source lines of code.</desc>
  {render_svg_defs()}
  <rect x="0.5" y="0.5" width="{CARD_WIDTH - 1}" height="{CARD_HEIGHT - 1}" rx="12" class="surface"/>
  <text x="{CARD_PADDING}" y="56" class="title">Code activity</text>
  <text x="{CARD_PADDING}" y="80" class="sub">{escape(subtitle)}</text>
  <text x="{CARD_WIDTH - CARD_PADDING}" y="56" class="sub" text-anchor="end">Updated {escape(card.updated_label)}</text>

{render_svg_stats(card)}

{commits_chart}

{changed_chart}

  <text x="{CARD_PADDING}" y="452" class="panelTitle">Language mix by source lines of code</text>
  <g clip-path="url(#langClip)">{language_bar}</g>
  {language_legend}
</svg>
"""


def write_svg(path: Path, svg: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(svg, encoding="utf-8")


def load_fixture(path: Path) -> tuple[list[Repository], list[CommitStat], LocMetrics]:
    data = json.loads(path.read_text(encoding="utf-8"))
    repositories = [
        Repository(
            name=item["name"],
            private=bool(item.get("private")),
            default_branch=item.get("default_branch", "main"),
        )
        for item in data.get("repositories", [])
    ]
    commits = [
        CommitStat(
            repo=item.get("repo", "fixture"),
            private=bool(item.get("private")),
            sha=item.get("sha", ""),
            date=datetime.fromisoformat(item["date"].replace("Z", "+00:00")),
            additions=int(item.get("additions", 0)),
            deletions=int(item.get("deletions", 0)),
            files=int(item.get("files", 0)),
        )
        for item in data.get("commits", [])
    ]
    totals = {item["language"]: int(item["loc"]) for item in data.get("languages", [])}
    files = {item["language"]: int(item.get("files", 0)) for item in data.get("languages", [])}
    return repositories, commits, loc_metrics_from_totals(totals, files, len(repositories))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate a GitHub code activity SVG.")
    parser.add_argument("--user", default=os.getenv("GITHUB_REPOSITORY_OWNER"), help="GitHub username or org.")
    parser.add_argument("--output", default="assets/code-metrics.svg", help="SVG output path.")
    parser.add_argument("--months", type=int, default=12, help="Number of months to include.")
    parser.add_argument("--token-env", default="METRICS_TOKEN", help="Primary token environment variable.")
    parser.add_argument("--fixture", type=Path, help="Use fixture JSON instead of calling GitHub.")
    args = parser.parse_args(argv)
    if args.months < 1:
        parser.error("--months must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    owner = args.user
    if not owner:
        print("error: --user is required when GITHUB_REPOSITORY_OWNER is not set", file=sys.stderr)
        return 2
    today = datetime.now(UTC).date()
    since = datetime.combine(first_day_months_ago(today, args.months), datetime.min.time(), tzinfo=UTC)

    if args.fixture:
        repositories, commits, loc = load_fixture(args.fixture)
    else:
        token = os.getenv(args.token_env) or os.getenv("GITHUB_TOKEN")
        client = GitHubClient(token or "")
        repositories = fetch_repositories(client, owner)
        commits = fetch_commit_stats(client, owner, repositories, since)
        loc = count_source_loc_from_archives(client, owner, repositories)

    config = CardConfig(owner=owner, today=today, months=args.months)
    card = build_card(config, repositories, commits, loc)
    write_svg(Path(args.output), render_svg(card))
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
