#!/usr/bin/env python3
"""Is the nginx fix for the dashboard image available? (read-only, no credentials)

Two routes, reported separately so a distro package is never mistaken for an official image:

  default   An image from Docker Hub's official nginxinc/nginx-unprivileged repository whose nginx
            is at or above the upstream fix version and whose own nginx, as Trivy identifies it,
            has no HIGH/CRITICAL finding with a fix.
  --alpine  The nginx package in Alpine's main repository for the base image's release: its
            version is at or above the upstream fix version, and Alpine's security tracker (secdb)
            lists every tracked CVE as fixed at or below it.

Upstream floor: the nginx.org security advisories page states, per CVE, "Not vulnerable: ..."
versions. The floor for a release line is the highest such version on that line across the
tracked CVEs. The changelog is not used for this: it has no 1.30.x entries.

A clean Trivy result is NOT proof of a fix: Trivy reports no nginx CVE for 1.31.7, which the
advisories list as vulnerable. So the upstream version is required even when Trivy is clean.

Usage:
  python scripts/ci/check_nginx_patch.py [--trivy PATH | --trivy-container aquasec/trivy:0.77.0]
  python scripts/ci/check_nginx_patch.py --alpine

Result and exit code:
  PATCH AVAILABLE       0  the route's checks passed
  PATCH NOT AVAILABLE   1  the sources were read and no candidate qualifies
  VERIFICATION FAILED   2  a source, registry, docker or Trivy step could not be completed
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

IMAGE = "nginxinc/nginx-unprivileged"
SUFFIX = "alpine3.24"  # the base image variant TraceGuard pins (Alpine 3.24)
ALPINE_BRANCH = "v3.24"
BRANCH = "1.30"  # the nginx release line TraceGuard runs
NEWEST_CANDIDATES = 3
ADVISORIES = "https://nginx.org/en/security_advisories.html"
ALPINE_SECDB = "https://secdb.alpinelinux.org/{branch}/main.json"
ALPINE_INDEX = "https://dl-cdn.alpinelinux.org/alpine/{branch}/main/x86_64/APKINDEX.tar.gz"
HUB_TAGS = "https://hub.docker.com/v2/repositories/{image}/tags?page_size=100&page={page}&name=1.3"
# CVEs reported by Trivy 0.77.0 for nginx 1.30.6-r1 in the dashboard image (2026-12-21).
TRACKED_CVES = ["CVE-2026-113425", "CVE-2026-121810", "CVE-2026-123007",
                "CVE-2026-123633", "CVE-2026-118899", "CVE-2026-123634"]


class VerificationError(Exception):
    """A step could not be completed; the result is then unknown, never 'not available'."""


@dataclass
class Report:
    lines: list[str] = field(default_factory=list)

    def add(self, text: str) -> None:
        self.lines.append(text)
        print(text, flush=True)


def version_key(text: str) -> tuple[int, ...]:
    """'1.30.9' -> (1, 30, 9)."""
    match = re.match(r"\d+(?:\.\d+)*", text)
    if not match:
        raise VerificationError(f"unexpected version {text!r}")
    return tuple(int(p) for p in match.group(0).split("."))


def apk_key(text: str) -> tuple[tuple[int, ...], int]:
    """'1.30.9-r0' -> ((1, 30, 9), 0): the upstream part first, then the Alpine revision."""
    match = re.match(r"(\d+(?:\.\d+)*)(?:-r(\d+))?$", text)
    if not match:
        raise VerificationError(f"unexpected package version {text!r}")
    return version_key(match.group(1)), int(match.group(2) or 0)


def fetch(url: str, attempts: int = 3) -> bytes:
    """GET with a timeout and retries (backoff). Raises VerificationError when it cannot."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "traceguard-nginx-check"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # a definitive answer, not a transient failure
                raise VerificationError(f"not found: {url}") from None
            last = exc
        except Exception as exc:  # network or TLS error
            last = exc
        time.sleep(2 ** attempt)
    raise VerificationError(f"could not fetch {url} ({type(last).__name__})")


# ---------------------------------------------------------------- upstream (nginx.org)
def upstream_advisories() -> dict[str, dict[str, str]]:
    """CVE -> {release line: highest 'Not vulnerable' version on that line}."""
    text = fetch(ADVISORIES).decode("utf-8", errors="replace")
    flat = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    result: dict[str, dict[str, str]] = {}
    for cve in TRACKED_CVES:
        match = re.search(rf"{cve} Not vulnerable: (.*?) Vulnerable:", flat)
        if not match:
            raise VerificationError(f"nginx.org advisories do not state the fix for {cve}")
        versions = re.findall(r"(\d+\.\d+\.\d+)\+", match.group(1))
        if not versions:
            raise VerificationError(f"unreadable 'Not vulnerable' list for {cve}")
        by_line: dict[str, str] = {}
        for version in versions:
            line = ".".join(version.split(".")[:2])
            if line not in by_line or version_key(version) > version_key(by_line[line]):
                by_line[line] = version
        result[cve] = by_line
    return result


def required_for_line(advisories: dict[str, dict[str, str]], line: str) -> str:
    """The highest fix version on a release line across all tracked CVEs.

    A CVE with no fixed version on that line is unknown there, so nothing on that line can be
    called fixed: this raises instead of guessing."""
    missing = [cve for cve, lines in advisories.items() if line not in lines]
    if missing:
        raise VerificationError(f"nginx.org gives no fixed version on the {line} line for "
                                f"{', '.join(missing)}")
    return max((lines[line] for lines in advisories.values()), key=version_key)


# ---------------------------------------------------------------- official Docker image
def hub_tags(image: str) -> list[str]:
    names: list[str] = []
    for page in range(1, 21):
        try:
            results = json.loads(fetch(HUB_TAGS.format(image=image, page=page))).get("results", [])
        except VerificationError:
            if page == 1:
                raise
            break  # the API answers 404 past its last page
        names += [r["name"] for r in results]
        if len(results) < 100:
            break
    if not names:
        raise VerificationError(f"no tags returned for {image}")
    return names


def candidates(tags: list[str], suffix: str) -> list[str]:
    pattern = re.compile(rf"^(\d+\.\d+\.\d+)-{re.escape(suffix)}$")
    found = [(m.group(1), t) for t in tags if (m := pattern.match(t))]
    return [t for _, t in sorted(found, key=lambda x: version_key(x[0]), reverse=True)]


def run(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VerificationError(f"{cmd[0]} failed to run ({type(exc).__name__})") from None


def image_digest(ref: str) -> str:
    out = run(["docker", "buildx", "imagetools", "inspect", ref])
    if out.returncode != 0:
        raise VerificationError(f"registry lookup failed for {ref}")
    match = re.search(r"^Digest:\s+(sha256:[0-9a-f]{64})", out.stdout, re.M)
    if not match:
        raise VerificationError(f"no digest in registry response for {ref}")
    return match.group(1)


def image_nginx_version(ref: str) -> str:
    out = run(["docker", "run", "--rm", "--entrypoint", "nginx", ref, "-v"])
    match = re.search(r"nginx/(\d+\.\d+\.\d+)", out.stdout + out.stderr)
    if out.returncode != 0 or not match:
        raise VerificationError(f"could not read the nginx version in {ref}")
    return match.group(1)


def nginx_scan(ref: str, trivy: list[str]) -> tuple[list[str], list[str]]:
    """(nginx packages Trivy identified, HIGH/CRITICAL nginx findings with a fix)."""
    out = run([*trivy, "image", "--scanners", "vuln", "--pkg-types", "os,library",
               "--severity", "HIGH,CRITICAL", "--ignore-unfixed", "--list-all-pkgs",
               "--format", "json", ref], timeout=900)
    if out.returncode != 0:
        raise VerificationError(f"trivy could not scan {ref}")
    results = json.loads(out.stdout).get("Results", [])
    packages = sorted(f"{p['Name']} {p['Version']}" for r in results
                      for p in r.get("Packages") or [] if p["Name"] == "nginx")
    findings = sorted(f"{v['VulnerabilityID']} {v['InstalledVersion']}->{v.get('FixedVersion')}"
                      for r in results for v in r.get("Vulnerabilities") or []
                      if v["PkgName"] == "nginx")
    return packages, findings


def check_official(rep: Report, trivy: list[str], floor: str) -> int:
    rep.add(f"2. Official image tags (Docker Hub); nginx {BRANCH}.x must be >= {floor}")
    # Only tags at or above the floor are candidates; a lower tag is never scanned or reported.
    found = [t for t in candidates(hub_tags(IMAGE), SUFFIX)
             if t.startswith(BRANCH + ".") and version_key(t.split("-")[0]) >= version_key(floor)]
    found = found[:NEWEST_CANDIDATES]
    if not found:
        rep.add(f"   no {BRANCH}.x tag at or above {floor} for {SUFFIX}")
        rep.add("PATCH NOT AVAILABLE")
        return 1
    rep.add(f"   candidates (newest first): {', '.join(found)}")
    for tag in found:
        ref = f"{IMAGE}:{tag}"
        rep.add(f"3. {ref}")
        digest = image_digest(ref)
        version = image_nginx_version(ref)
        packages, findings = nginx_scan(ref, trivy)
        rep.add(f"   digest {digest}")
        rep.add(f"   nginx {version} (image reports); Trivy identifies: "
                f"{', '.join(packages) or 'no nginx package'}")
        if not packages:
            raise VerificationError(f"Trivy does not identify nginx in {ref}, so a clean scan "
                                    "would prove nothing")
        rep.add(f"   HIGH/CRITICAL nginx findings with a fix: {len(findings)}")
        for finding in findings:
            rep.add(f"     - {finding}")
        if version_key(version) < version_key(floor):
            rep.add("   below the upstream fix version: does not qualify")
            continue
        if not findings:
            rep.add("PATCH AVAILABLE (official nginx image)")
            rep.add(f"verified: {ref}@{digest}  (pin this digest in web/Dockerfile)")
            return 0
    rep.add("PATCH NOT AVAILABLE (no official candidate qualifies)")
    return 1


# ---------------------------------------------------------------- Alpine distro package
def alpine_installed_version() -> str:
    raw = gzip.decompress(fetch(ALPINE_INDEX.format(branch=ALPINE_BRANCH)))
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        index = tar.extractfile("APKINDEX").read().decode("utf-8")
    for stanza in index.split("\n\n"):
        fields = dict(line.split(":", 1) for line in stanza.splitlines() if ":" in line)
        if fields.get("P") == "nginx":
            return fields["V"].strip()
    raise VerificationError("nginx not found in the Alpine package index")


def alpine_fixed_versions() -> dict[str, list[str]]:
    """CVE -> Alpine nginx versions that Alpine's security tracker lists as fixing it."""
    data = json.loads(fetch(ALPINE_SECDB.format(branch=ALPINE_BRANCH)))
    fixed: dict[str, list[str]] = {}
    for pkg in data.get("packages", []):
        if pkg.get("pkg", {}).get("name") != "nginx":
            continue
        for version, ids in pkg["pkg"].get("secfixes", {}).items():
            for cve in ids:
                fixed.setdefault(cve, []).append(version)
    if not fixed:
        raise VerificationError("Alpine security tracker has no nginx entries")
    return fixed


def check_alpine(rep: Report, floor: str) -> int:
    version = alpine_installed_version()
    rep.add(f"2. Alpine {ALPINE_BRANCH} main: nginx package {version}")
    if apk_key(version)[0] < version_key(floor):
        rep.add(f"   upstream part of {version} is below the fix version {floor}")
        rep.add("PATCH NOT AVAILABLE")
        return 1
    fixed = alpine_fixed_versions()
    rep.add("3. Alpine security tracker (secdb): nginx fix per CVE, on the 1.30 line")
    failed = []
    for cve in TRACKED_CVES:
        fixes = [v for v in fixed.get(cve, []) if v.startswith(BRANCH + ".")]
        if not fixes:
            failed.append(cve)
            rep.add(f"   {cve}: no fix listed for nginx {BRANCH}.x")
            continue
        earliest = min(fixes, key=apk_key)
        covered = apk_key(version) >= apk_key(earliest)
        rep.add(f"   {cve}: fixed in {earliest}; installed {version} "
                f"{'covers it' if covered else 'does NOT cover it'}")
        if not covered:
            failed.append(cve)
    if failed:
        rep.add("PATCH NOT AVAILABLE (no Alpine fix shown for: " + ", ".join(failed) + ")")
        return 1
    rep.add("PATCH AVAILABLE (Alpine distro package, not an official nginx image)")
    rep.add(f"pin: nginx={version} from Alpine {ALPINE_BRANCH} main")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--alpine", action="store_true",
                    help="check Alpine's nginx package instead of an official image")
    ap.add_argument("--trivy", default=shutil.which("trivy") or "",
                    help="path to the Trivy CLI (default: found on PATH)")
    ap.add_argument("--trivy-container", default="",
                    help="run Trivy from this container image, e.g. aquasec/trivy:0.77.0")
    args = ap.parse_args(argv)
    rep = Report()
    rep.add(f"nginx patch check ({'Alpine package' if args.alpine else 'official image'})")
    try:
        rep.add("1. Upstream (nginx.org security advisories)")
        advisories = upstream_advisories()
        for cve in TRACKED_CVES:
            rep.add(f"   {cve}: not vulnerable from nginx {advisories[cve][BRANCH]}+")
        floor = required_for_line(advisories, BRANCH)
        rep.add(f"   floor for nginx {BRANCH}.x: {floor}")
        if args.alpine:
            return check_alpine(rep, floor)
        if args.trivy_container:
            # A named volume keeps Trivy's vulnerability database between runs (no host path).
            trivy = ["docker", "run", "--rm", "-v", "/var/run/docker.sock:/var/run/docker.sock",
                     "-v", "traceguard-trivy-cache:/root/.cache", args.trivy_container]
        elif args.trivy:
            trivy = [args.trivy]
        else:
            raise VerificationError("the Trivy CLI (--trivy) or a Trivy container image "
                                    "(--trivy-container) is required: version numbers alone "
                                    "are not enough to show the CVEs are fixed")
        if not shutil.which("docker"):
            raise VerificationError("docker is required to read the registry digest and version")
        return check_official(rep, trivy, floor)
    except VerificationError as exc:
        rep.add(f"VERIFICATION FAILED: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
