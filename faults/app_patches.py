"""The second applications' update patches, read from their own problem records.

`faults/change_induced/online_boutique/OB-UPD-NNN.{patch,yaml,md}` and `faults/change_induced/train_ticket/TT-UPD-NNN.*` are
unified diffs against the services monorepo at the application's image pin. A hunk under the
service's source rebuilds its image; a hunk under the application's manifests changes its
Deployment or Service the way redeploying those manifests would. Both are read from the patch
itself, and the service, the subtype and the author's measured treatment build from the YAML record
beside it, so nothing here restates the corpus. The injector is `faults.app_patch_actuator`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

PROBLEMS = Path(__file__).resolve().parent / "change_induced"

_PATCH_ID = re.compile(r"(?P<prefix>OB|TT)-UPD-\d{3}")
_CHANGED_FILE = re.compile(r"^(?:\+\+\+ b/|--- a/)(?P<path>\S+)$", re.MULTILINE)

_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
"""The catalog loads every record on import, and the C loader keeps that off every harness start."""

CATEGORY = {"code": "code-bug", "configuration": "configuration"}
"""A record's SoCC'22 main type, as the taxonomy category its card carries."""


class AppPatchError(ValueError):
    """A second-application patch record that is missing or inconsistent."""


@dataclass(frozen=True)
class AppLayout:
    """Where one application's patches live, and which of their paths are manifests."""

    app: str
    prefix: str
    directory: Path
    source_subdir: str
    manifest_dir: str


LAYOUTS = {
    "OB": AppLayout(
        "online-boutique", "OB", PROBLEMS / "online_boutique", "online-boutique", "online-boutique/helm-chart/"
    ),
    "TT": AppLayout(
        "train-ticket",
        "TT",
        PROBLEMS / "train_ticket",
        "train-ticket",
        "train-ticket/deployment/kubernetes-manifests/",
    ),
}


@dataclass(frozen=True)
class AppPatch:
    id: str
    app: str
    service: str
    category: str
    subtype: str
    title: str
    patch_file: Path
    source_subdir: str
    source_commit: str
    source_files: tuple[str, ...]
    manifest_files: tuple[str, ...]
    treatment: dict[str, Any]
    """The author's measured treatment image contents: the file or jar entries whose hashes show
    the patch reached the image. Empty for a patch with no source hunk."""

    @property
    def problem_id(self) -> str:
        return f"patch-{self.id.lower()}"

    @property
    def rebuilds(self) -> bool:
        return bool(self.source_files)

    @property
    def reconfigures(self) -> bool:
        return bool(self.manifest_files)


def _treatment(record: dict[str, Any]) -> dict[str, Any]:
    builds = [build for build in record.get("source_builds") or [] if build.get("variant") == "treatment"]
    return dict(builds[0].get("image_contents") or {}) if builds else {}


def load(patch_id: str) -> AppPatch:
    match = _PATCH_ID.fullmatch(patch_id)
    if not match:
        raise AppPatchError(f"{patch_id!r} is not an OB-UPD-NNN or TT-UPD-NNN patch id")
    layout = LAYOUTS[match["prefix"]]
    patch_file = layout.directory / f"{patch_id}.patch"
    record_file = layout.directory / f"{patch_id}.yaml"
    if not patch_file.is_file() or not record_file.is_file():
        raise AppPatchError(f"{patch_id}: expected both {patch_file.name} and {record_file.name}")
    record = yaml.load(record_file.read_text(encoding="utf-8"), Loader=_LOADER)
    if record.get("problem_id") != patch_id or record.get("app") != layout.app:
        raise AppPatchError(f"{record_file}: problem_id and app must be {patch_id!r} and {layout.app!r}")
    if record.get("category") not in CATEGORY:
        raise AppPatchError(f"{record_file}: category {record.get('category')!r} is not one of {sorted(CATEGORY)}")
    changed = sorted(set(_CHANGED_FILE.findall(patch_file.read_text(encoding="utf-8"))) - {"/dev/null"})
    outside = [path for path in changed if not path.startswith(f"{layout.source_subdir}/")]
    if outside or not changed:
        raise AppPatchError(f"{patch_file}: every changed path must sit under {layout.source_subdir}/, got {changed}")
    manifests = tuple(path for path in changed if path.startswith(layout.manifest_dir))
    sources = tuple(path for path in changed if not path.startswith(layout.manifest_dir))
    treatment = _treatment(record)
    if sources and not treatment:
        raise AppPatchError(f"{record_file}: a patch with source hunks needs its measured treatment build")
    return AppPatch(
        id=patch_id,
        app=layout.app,
        service=str(record["service"]),
        category=CATEGORY[record["category"]],
        subtype=str(record["socc_subtype"]),
        title=str(record["title"]),
        patch_file=patch_file,
        source_subdir=layout.source_subdir,
        source_commit=str(record["source_commit"]),
        source_files=sources,
        manifest_files=manifests,
        treatment=treatment,
    )


def load_all() -> tuple[AppPatch, ...]:
    ids = sorted(path.stem for layout in LAYOUTS.values() for path in layout.directory.glob("*-UPD-*.patch"))
    return tuple(load(patch_id) for patch_id in ids)
