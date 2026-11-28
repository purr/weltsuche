"""what a repo url names (Source, parse_source), and the urls a host serves:
a file's page, its raw bytes, the archive downloads."""

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit


_ARCHIVE_EXT = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tbz", ".tar.zst", ".tzst", ".tar",
                ".zip", ".crate", ".whl", ".jar", ".nupkg", ".vsix", ".egg")
_GITLAB_HOSTS = {"gitlab.com", "salsa.debian.org", "invent.kde.org", "framagit.org", "code.videolan.org",
                 "source.puri.sm", "git.drupalcode.org", "dev.gajim.org", "foss.heptapod.net"}
_GITEA_HOSTS = {"codeberg.org", "gitea.com", "code.forgejo.org", "next.forgejo.org", "git.disroot.org",
                "codefloe.com", "git.gay", "try.gitea.io"}
_PREFIX_HOSTS = {"github": "github.com", "gitlab": "gitlab.com", "codeberg": "codeberg.org", "gitee": "gitee.com",
                 "bitbucket": "bitbucket.org", "sourcehut": "git.sr.ht", "srht": "git.sr.ht"}
_PACKAGE_KINDS = {"npm": "npm", "pypi": "pypi", "pip": "pypi", "crates": "crates", "crate": "crates",
                  "cargo": "crates"}
_PACKAGES = ("npm", "pypi", "crates")
_NAME = re.compile(r"[A-Za-z0-9_.~-]+")
# where forges serve files that are no part of a commit: release assets
# (github, gitea, gitee), bitbucket's downloads, gitlab's uploads and packages
_ASSET_PATH = re.compile(r"/(?:releases/download|-/releases/[^/]+/downloads|downloads|uploads|-/project/\d+/uploads"
                         r"|-/package_files)/", re.I)
_PACKAGE_NAME = re.compile(r"(@[a-z0-9][\w.-]*/)?[A-Za-z0-9][\w.-]*")
_HEX40 = re.compile(r"[0-9a-f]{40}")


@dataclass
class Source:
    """what the caller named. `tail`: the segments after tree/blob/src, a
    ref and a path whose border only the list of refs can tell (a branch
    may have a slash in its name); `file` a path the url names outright."""
    kind: str  # github gitlab gitea gitee sourcehut bitbucket git archive npm pypi crates
    domain: str = ""
    path: str = ""
    archive_url: str = ""
    version: str = ""
    ref: str = ""
    tail: tuple = ()
    file: str = ""
    line: int | None = None
    # what the url names inside the repository: "file", "dir", or "path"
    # (a forge's src/ page, which may be either); "" for none
    points_at: str = ""
    # a self-hosted forge may serve plain http (http://host:3000/o/r); every
    # url of it was made https and failed (2026-11-25). known forges: https
    scheme: str = "https"

    @property
    def origin(self):
        return f"{self.scheme}://{self.domain}"

    @property
    def label(self):
        if self.kind in _PACKAGES:
            return f"{self.kind}:{self.path}"
        if self.kind == "archive":
            return self.archive_url
        # an http copy is no stand-in for the https one: its own stored copy
        return f"{self.domain}/{self.path}" if self.scheme == "https" else f"{self.origin}/{self.path}"

    @property
    def web(self):
        if self.kind == "npm":
            return f"https://www.npmjs.com/package/{self.path}"
        if self.kind == "pypi":
            return f"https://pypi.org/project/{self.path}/"
        if self.kind == "crates":
            return f"https://crates.io/crates/{self.path}"
        if self.kind == "archive":
            return self.archive_url
        return f"{self.origin}/{self.path}"

    @property
    def name(self):
        return self.path.rstrip("/").rsplit("/", 1)[-1]

    def git_bases(self):
        """smart-http bases to try, the usual spelling first: sourcehut
        answers only without .git (http 404 with it, 2026-11-24)."""
        if self.kind in _PACKAGES or self.kind == "archive":
            return []
        base = f"{self.origin}/{self.path}"
        return [base] if self.kind == "sourcehut" else [base + ".git", base]


def _segments(path):
    return [unquote(s) for s in path.split("/") if s]


def _strip_archive_ext(name):
    for ext in sorted(_ARCHIVE_EXT, key=len, reverse=True):
        if name.lower().endswith(ext):
            return name[: -len(ext)]
    return name


def _package(kind, spec):
    """npm:name@1.2.3, npm:@scope/name, pypi:name==1.0, crates:name@0.4."""
    spec = spec.strip().strip("/")
    if kind == "npm":
        scoped = spec.startswith("@")
        name, _, version = (spec[1:] if scoped else spec).partition("@")
        name = "@" + name if scoped else name
    elif kind == "pypi":
        name, _, version = re.sub(r"==|@", "\0", spec, count=1).partition("\0")
    else:
        name, _, version = spec.partition("@")
    name, version = name.strip(), version.strip()
    if not _PACKAGE_NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a {kind} package name")
    domain = {"npm": "registry.npmjs.org", "pypi": "pypi.org", "crates": "crates.io"}[kind]
    return Source(kind, domain=domain, path=name if kind == "npm" else name.lower(), version=version)


def parse_source(text):
    """the Source a url (or owner/repo, github:owner/repo, git@host:owner/
    repo, npm:name, pypi:name, crates:name) names; ValueError with the
    reason when it names none."""
    s = (text or "").strip()
    if not s:
        raise ValueError("no repository given: a url like https://github.com/owner/repo, or owner/repo for github")
    m = re.match(r"(?i)^(npm|pypi|pip|crates?|cargo):(.+)$", s)
    if m:
        return _package(_PACKAGE_KINDS[m[1].lower()], m[2])
    m = re.match(r"(?i)^(github|gitlab|codeberg|gitee|bitbucket|sourcehut|srht):(?!//)(.+)$", s)
    if m:
        s = f"https://{_PREFIX_HOSTS[m[1].lower()]}/{m[2].strip().strip('/')}"
    # an ssh or git-daemon url: the repository is the same over https, its
    # port is not (ssh://git@host:2222/o/r read 2222 as the owner, 2026-11-24)
    m = re.match(r"^(?:ssh|git)://(?:[^@/]+@)?([^:/]+)(?::\d*)?/(.+)$", s)
    if m:
        s = f"https://{m[1]}/{m[2]}"
    m = re.match(r"^git@([^:/]+)[:/](.+)$", s)
    if m:
        s = f"https://{m[1]}/{m[2]}"
    if "://" not in s:
        first = s.split("/")[0]
        if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?", s) and "." not in first:
            s = "https://github.com/" + s.strip("/")
        elif "." in first:
            s = "https://" + s
        else:
            raise ValueError(f"{s!r} is no url and no owner/repo")
    parts = urlsplit(s)
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"{s}: only http(s) urls name a repository")
    full = (parts.hostname or "").lower()
    host = full.removeprefix("www.")
    if not host:
        raise ValueError(f"{s}: no host")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"{s}: the port is not a number from 0 to 65535") from None
    # a self-hosted forge often listens on a port of its own (gitea's 3000)
    # and on a www. name; both are part of where it is. they were dropped,
    # and the requests went to another place (2026-11-24). known forges
    # keep their plain names
    named = f"[{full}]" if ":" in full else full
    netloc = named if port in (None, 443 if parts.scheme == "https" else 80) else f"{named}:{port}"
    segs = _segments(parts.path)
    m = re.match(r"L(\d+)", parts.fragment or "")
    line = int(m.group(1)) if m else None

    if host in ("npmjs.com", "npmjs.org") and segs[:1] == ["package"] and len(segs) > 1:
        scoped = segs[1].startswith("@")
        name = "/".join(segs[1:3]) if scoped else segs[1]
        rest = segs[3:] if scoped else segs[2:]
        return _package("npm", name + (f"@{rest[1]}" if rest[:1] == ["v"] and len(rest) > 1 else ""))
    if host == "pypi.org" and segs[:1] == ["project"] and len(segs) > 1:
        return _package("pypi", segs[1] + (f"=={segs[2]}" if len(segs) > 2 else ""))
    if host == "crates.io" and segs[:1] == ["crates"] and len(segs) > 1:
        return _package("crates", segs[1] + (f"@{segs[2]}" if len(segs) > 2 and segs[2][:1].isdigit() else ""))
    if host == "codeload.github.com" and len(segs) >= 4:
        return Source("github", "github.com", f"{segs[0]}/{segs[1].removesuffix('.git')}", ref="/".join(segs[3:]))
    if host == "raw.githubusercontent.com" and len(segs) >= 3:
        tail = segs[2:]
        if tail[:2] in (["refs", "heads"], ["refs", "tags"]) and len(tail) > 3:
            return Source("github", "github.com", f"{segs[0]}/{segs[1]}", ref=tail[2], file="/".join(tail[3:]),
                          line=line, points_at="file")
        return Source("github", "github.com", f"{segs[0]}/{segs[1]}", tail=tuple(tail), line=line, points_at="file")
    if host == "api.github.com" and segs[:1] == ["repos"] and len(segs) >= 3:
        return Source("github", "github.com", f"{segs[1]}/{segs[2]}")
    if host == "gist.github.com" and segs:
        return Source("git", "gist.github.com", segs[-1] if len(segs) <= 2 else segs[1])
    # a release asset, a download or an upload on a forge is that file, not
    # the repository: github's releases/download/<tag>/<file>.tar.zst was
    # read as the default branch, and the reply showed something else than
    # what was asked for (2026-11-24)
    if parts.path.lower().endswith(_ARCHIVE_EXT) and _ASSET_PATH.search(parts.path):
        return Source("archive", netloc, archive_url=s.split("#")[0])
    if host == "github.com":
        return _forge("github", host, segs, line, ("tree", "blob", "raw", "blame", "edit", "commits"))
    if host == "gitee.com":
        return _forge("gitee", host, segs, line, ("tree", "blob", "raw", "blame", "commits"))
    if host == "bitbucket.org":
        return _forge("bitbucket", host, segs, line, ("src", "raw", "commits"))
    if host == "git.sr.ht":
        return _sourcehut(host, segs, line)
    if host in _GITLAB_HOSTS and port is None:
        return _gitlab(host, parts.path, line)
    if host.startswith("gitlab.") or "/-/" in parts.path + "/":
        return _at(_gitlab(netloc, parts.path, line), parts.scheme)
    forge_archive = len(segs) >= 4 and segs[2] == "archive" and host in _GITEA_HOSTS
    if parts.path.lower().endswith(_ARCHIVE_EXT) and not forge_archive:
        return Source("archive", netloc, archive_url=s.split("#")[0])
    if host in _GITEA_HOSTS and port is None:
        return _gitea(host, segs, line)
    if host in _GITEA_HOSTS or (len(segs) >= 5 and segs[2] in ("src", "raw") and segs[3] in ("branch", "tag", "commit")):
        return _at(_gitea(netloc, segs, line), parts.scheme)
    # an unknown host: a forge-shaped url names owner/repo, anything else is
    # taken as the repository's own path
    if len(segs) >= 3 and segs[2] in ("tree", "blob", "raw", "commit"):
        return _at(_forge("git", netloc, segs, line, ("tree", "blob", "raw")), parts.scheme)
    if not segs:
        raise ValueError(f"{s}: no repository path")
    return Source("git", netloc, "/".join(segs).removesuffix(".git"), scheme=parts.scheme)


def _at(src, scheme):
    """`src` served over `scheme`: a host that is no known forge is asked
    the way the url names it."""
    src.scheme = scheme
    return src


def _forge(kind, host, segs, line, kinds):
    """github-shaped urls: owner/repo, then tree|blob|raw/<ref>/<path>,
    commit/<sha>, releases/tag/<tag>, archive/<ref>.tar.gz, get/<ref>.*."""
    if len(segs) < 2:
        raise ValueError(f"a {host} url names owner/repo")
    owner, name = segs[0], segs[1].removesuffix(".git")
    if not (_NAME.fullmatch(owner) and _NAME.fullmatch(name)):
        raise ValueError(f"{owner}/{name} is not a repository name")
    src = Source(kind, host, f"{owner}/{name}", line=line)
    rest = segs[2:]
    if not rest:
        return src
    k = rest[0]
    if k in kinds and len(rest) > 1:
        src.tail = tuple(rest[1:])
        src.points_at = {"blob": "file", "raw": "file", "blame": "file", "edit": "file", "tree": "dir",
                         "src": "path"}.get(k, "")
    elif k in ("commit", "commits") and len(rest) > 1:
        src.ref = rest[1]
    elif k == "releases" and rest[1:2] == ["tag"] and len(rest) > 2:
        src.ref = "/".join(rest[2:])
    elif k in ("archive", "get") and len(rest) > 1:
        src.ref = _strip_archive_ext("/".join(rest[1:])).removeprefix("refs/heads/").removeprefix("refs/tags/")
    return src


def _gitlab(host, path, line):
    project, sep, after = path.strip("/").partition("/-/")
    project = project.removesuffix(".git")
    if not project:
        raise ValueError(f"{host}: no project path")
    src = Source("gitlab", host, project, line=line)
    rest = _segments(after) if sep else []
    if rest:
        k = rest[0]
        if k in ("tree", "blob", "raw", "blame", "commits") and len(rest) > 1:
            src.tail = tuple(rest[1:])
            src.points_at = "dir" if k == "tree" else "" if k == "commits" else "file"
        elif k in ("commit", "tags", "archive") and len(rest) > 1:
            src.ref = rest[1]
    return src


def _gitea(host, segs, line):
    """gitea and forgejo: owner/repo/src/branch|tag|commit/<ref>/<path>."""
    if len(segs) < 2:
        raise ValueError(f"a {host} url names owner/repo")
    src = Source("gitea", host, f"{segs[0]}/{segs[1].removesuffix('.git')}", line=line)
    rest = segs[2:]
    if not rest:
        return src
    k = rest[0]
    if k in ("src", "raw", "media", "blame") and len(rest) > 2 and rest[1] in ("branch", "tag", "commit"):
        if rest[1] == "commit":
            src.ref, src.file = rest[2], "/".join(rest[3:])
        else:
            src.tail = tuple(rest[2:])
        src.points_at = "path" if k == "src" else "file"
    elif k in ("src", "raw") and len(rest) > 1:
        src.tail, src.points_at = tuple(rest[1:]), "path" if k == "src" else "file"
    elif k == "commit" and len(rest) > 1:
        src.ref = rest[1]
    elif k == "releases" and rest[1:2] == ["tag"] and len(rest) > 2:
        src.ref = rest[2]
    elif k == "archive" and len(rest) > 1:
        src.ref = _strip_archive_ext("/".join(rest[1:]))
    return src


def _sourcehut(host, segs, line):
    """~user/repo/tree/<ref>/item/<path>, ~user/repo/blob/<ref>/<path>."""
    if len(segs) < 2 or not segs[0].startswith("~"):
        raise ValueError("a sourcehut url names ~user/repo")
    src = Source("sourcehut", host, f"{segs[0]}/{segs[1]}", line=line)
    rest = segs[2:]
    if rest[:1] == ["tree"] and len(rest) > 1:
        if "item" in rest[2:]:
            i = rest.index("item", 2)
            src.ref, src.file, src.points_at = "/".join(rest[1:i]), "/".join(rest[i + 1:]), "path"
        else:
            src.ref, src.points_at = "/".join(rest[1:]), "dir"
    elif rest[:1] == ["blob"] and len(rest) > 2:
        src.tail, src.points_at = tuple(rest[1:]), "file"
    elif rest[:1] in (["commit"], ["log"]) and len(rest) > 1:
        src.ref = "/".join(rest[1:])
    return src


def web_file(src, sha, path, line=None):
    """the host's page of a file at a commit, to cite; "" for a host
    without one. braces stay unquoted, so the reply's template reads
    {path} and {line}."""
    p = quote(path, safe="/{}")
    anchor = f"#L{line}" if line else ""
    if src.kind in ("github", "gitee"):
        return f"{src.origin}/{src.path}/blob/{sha}/{p}{anchor}"
    if src.kind == "gitlab":
        return f"{src.origin}/{src.path}/-/blob/{sha}/{p}{anchor}"
    if src.kind == "gitea":
        return f"{src.origin}/{src.path}/src/commit/{sha}/{p}{anchor}"
    if src.kind == "sourcehut":
        return f"{src.origin}/{src.path}/tree/{sha}/item/{p}{anchor}"
    if src.kind == "bitbucket":
        return f"{src.origin}/{src.path}/src/{sha}/{p}" + (f"#lines-{line}" if line else "")
    return ""


def raw_file(src, sha, path):
    """a url that serves the file itself (fetch reads it, pdfs included)."""
    p = quote(path)
    if src.kind == "github":
        return f"https://raw.githubusercontent.com/{src.path}/{sha}/{p}"
    if src.kind == "gitlab":
        return f"{src.origin}/{src.path}/-/raw/{sha}/{p}"
    if src.kind == "gitea":
        return f"{src.origin}/{src.path}/raw/commit/{sha}/{p}"
    if src.kind == "gitee":
        return f"https://gitee.com/{src.path}/raw/{sha}/{p}"
    if src.kind == "sourcehut":
        return f"{src.origin}/{src.path}/blob/{sha}/{p}"
    if src.kind == "bitbucket":
        return f"https://bitbucket.org/{src.path}/raw/{sha}/{p}"
    return ""


def archive_urls(src, ref, sha):
    """the host's archive of a commit (or ref), for when the git route fails."""
    at = sha or ref or "HEAD"
    if src.kind == "github":
        return [f"https://codeload.github.com/{src.path}/tar.gz/{at}"]
    if src.kind == "gitlab":
        return [f"{src.origin}/{src.path}/-/archive/{at}/{src.name}-{at.replace('/', '-')}.tar.gz"]
    if src.kind == "gitea":
        return [f"{src.origin}/{src.path}/archive/{at}.tar.gz"]
    if src.kind == "bitbucket":
        return [f"https://bitbucket.org/{src.path}/get/{at}.tar.gz"]
    if src.kind == "sourcehut":
        return [f"{src.origin}/{src.path}/archive/{ref or at}.tar.gz"]
    if src.kind == "gitee":
        return [f"https://gitee.com/{src.path}/repository/archive/{ref or at}.zip"]
    return []
