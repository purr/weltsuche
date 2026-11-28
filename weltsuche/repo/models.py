"""the reply shapes of the repo tool and the failures its parts raise."""

from pydantic import BaseModel, Field


class RepoEntry(BaseModel):
    """one path of a listing. `size` in bytes; none for a file of a big
    repository whose contents were not fetched. a folder ("dir", its path
    ends in /) carries how many files are under it and their size; a link
    its target; a submodule the commit of the other repository."""
    path: str
    kind: str = "file"  # file, binary, dir, link, submodule, not-kept
    size: int | None = None
    files: int | None = None
    target: str = ""


class RepoMatch(BaseModel):
    """one matching line with the lines around it (long lines clipped)."""
    path: str
    line: int
    text: str
    before: list[str] = Field(default_factory=list)
    after: list[str] = Field(default_factory=list)


class RepoFile(BaseModel):
    """one file: `text` is a slice of it with line numbers (a pdf's text,
    extracted); `next_line` or `next_offset` continue it."""
    path: str
    kind: str = "text"  # text, pdf, binary, link, submodule
    size: int = 0
    lines_total: int = 0
    start_line: int = 0
    end_line: int = 0
    text: str = ""
    truncated: bool = False
    next_line: int | None = None
    next_offset: int | None = None
    raw_url: str = ""


class Manifest(BaseModel):
    """a package or build manifest, read: what the project calls itself and
    what it depends on."""
    path: str
    kind: str
    name: str = ""
    version: str = ""
    description: str = ""
    license: str = ""
    dependencies: list[str] = Field(default_factory=list)
    dependencies_total: int = 0
    scripts: list[str] = Field(default_factory=list)
    extra: dict[str, str] = Field(default_factory=dict)


class Commit(BaseModel):
    sha: str
    date: str = ""
    author: str = ""
    subject: str = ""


class Overview(BaseModel):
    """a repository at a glance. `languages` in percent of the bytes of
    code (of the files, when sizes are unknown); `facts` from the host
    (stars, topics, ...) or the registry."""
    description: str = ""
    facts: list[str] = Field(default_factory=list)
    license: str = ""
    languages: dict[str, float] = Field(default_factory=dict)
    files: int = 0
    size: int | None = None
    last_commit: Commit | None = None
    readme: str = ""
    readme_excerpt: str = ""
    top_level_tree: list[RepoEntry] = Field(default_factory=list)
    manifests: list[Manifest] = Field(default_factory=list)
    also: list[str] = Field(default_factory=list)
    submodules: list[str] = Field(default_factory=list)


class RepoReply(BaseModel):
    """`repo` names what was read, `ref` and `sha` the state of it, `via`
    how it was obtained. per action: `overview`; `tree` (tree and files;
    `total` entries in scope); `file` (read); `matches` (grep: `total`
    matching lines in `matched_files` of `searched` files). `blob_url` is
    the host's page of a path and line, to cite. `notes` say what was cut
    or left out and why, `error` why there is no answer."""
    repo: str = ""
    url: str = ""
    ref: str = ""
    sha: str = ""
    action: str = ""
    via: str = ""
    cached: bool = False
    overview: Overview | None = None
    tree: list[RepoEntry] = Field(default_factory=list)
    file: RepoFile | None = None
    matches: list[RepoMatch] = Field(default_factory=list)
    total: int = 0
    searched: int = 0
    matched_files: int = 0
    blob_url: str = ""
    notes: list[str] = Field(default_factory=list)
    error: str = ""


class _Failed(Exception):
    """a named failure: the message is the reply's error."""


class GitError(Exception):
    """a git server answered, but not with what was asked: an ERR line, a
    status other than 200, a stream that is not git's."""


class PackError(Exception):
    """a pack or archive that cannot be read: cut off, corrupt, of a format
    this reader does not know, or its reading was stopped."""


class _TooBig(Exception):
    """a download passed its cap: `cap` bytes, or with `objects` (the count
    a pack's header announced) `cap` objects. the transfer was stopped."""

    def __init__(self, size, cap, objects=None):
        self.size, self.cap, self.objects = size, cap, objects
        super().__init__(f"{objects:,} objects in the pack, more than {cap:,}; stopped before any file came"
                         if objects is not None else
                         f"more than {cap / 1e6:.0f} mb; stopped after {size / 1e6:.1f} mb")


class _TooBroad(Exception):
    """more files to fetch by blob id (`n`) than one action may (`cap`)."""

    def __init__(self, n, cap):
        super().__init__(n, cap)
        self.n, self.cap = n, cap


class _Slow(TimeoutError):
    """a download that did not finish within its `seconds`, `size` bytes in.
    a TimeoutError, so every caller that catches one still does."""

    def __init__(self, seconds, size):
        super().__init__(f"the download did not finish within {seconds:.0f} s ({size / 1e6:.1f} mb had arrived)")
        self.seconds, self.size = seconds, size


class _TooLarge(Exception):
    """a pack object too big to keep (or a delta whose base was): read
    past, left out."""
